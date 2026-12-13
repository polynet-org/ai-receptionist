"""Real-time Pipecat voice pipeline for Plivo Bidirectional Audio Streaming."""

from __future__ import annotations

import time

from fastapi import WebSocket
from loguru import logger
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.utils import parse_telephony_websocket
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.turns.user_start import (
    TranscriptionUserTurnStartStrategy,
    VADUserTurnStartStrategy,
)
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from voice_engine.cache import TenantCache
from voice_engine.config import Settings, get_settings
from voice_engine.db import DatabaseManager
from voice_engine.models import TenantConfig, normalize_phone
from voice_engine.post_call import finalize_call
from voice_engine.providers import get_provider_factory
from voice_engine.tools import (
    CallSessionState,
    build_system_prompt,
    register_tenant_tools,
)


async def run_voice_session(
    *,
    websocket: WebSocket,
    tenant: TenantConfig,
    caller_phone: str,
    call_uuid: str,
    direction: str,
    db: DatabaseManager,
    cache: TenantCache,
    settings: Settings | None = None,
) -> None:
    """Attach a Plivo WebSocket connection to a tenant-configured Pipecat pipeline."""
    cfg = settings or get_settings()
    _, call_data = await parse_telephony_websocket(websocket)

    stream_id = call_data.get("stream_id", "")
    resolved_call_id = call_uuid or call_data.get("call_id", "")
    normalized_caller = normalize_phone(caller_phone)

    auto_hangup = bool(resolved_call_id and cfg.plivo_auth_id and cfg.plivo_auth_token)
    serializer = PlivoFrameSerializer(
        stream_id=stream_id,
        call_id=resolved_call_id or None,
        auth_id=cfg.plivo_auth_id or None,
        auth_token=cfg.plivo_auth_token or None,
        params=PlivoFrameSerializer.InputParams(
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            auto_hang_up=auto_hangup,
        ),
    )

    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
        ),
    )

    system_prompt = build_system_prompt(tenant, normalized_caller)
    provider_factory = get_provider_factory(tenant, cfg)
    stt = provider_factory.create_stt(tenant)
    llm = provider_factory.create_llm(tenant, system_instruction=system_prompt)
    tts = provider_factory.create_tts(tenant)

    session_state = CallSessionState(
        tenant=tenant,
        caller_phone=normalized_caller,
        plivo_call_uuid=resolved_call_id,
        direction=direction or "inbound",
    )
    tools = register_tenant_tools(llm, db, session_state)

    context = LLMContext(messages=[], tools=tools)

    vad = SileroVADAnalyzer(
        params=VADParams(
            min_volume=0.55,
            start_secs=0.2,
            stop_secs=0.2,
        )
    )
    turn_strategies = UserTurnStrategies(
        start=[VADUserTurnStartStrategy(), TranscriptionUserTurnStartStrategy()],
        stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=LocalSmartTurnAnalyzerV3())],
    )

    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=vad,
            user_turn_strategies=turn_strategies,
        ),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            llm,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            allow_interruptions=True,
        ),
    )

    started_at = time.monotonic()
    finalized = False

    async def _finalize_once() -> None:
        nonlocal finalized
        if finalized:
            return
        finalized = True
        ended_at = time.monotonic()
        try:
            await finalize_call(
                db=db,
                cache=cache,
                state=session_state,
                messages=context.get_messages(),
                started_at_monotonic=started_at,
                ended_at_monotonic=ended_at,
                settings=cfg,
            )
        except Exception as exc:
            logger.exception(f"[{tenant.slug}] Failed to finalize call {resolved_call_id}: {exc}")

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport_obj, client):
        nonlocal started_at
        started_at = time.monotonic()
        logger.info(
            f"[{tenant.slug}] Call connected: call_uuid={resolved_call_id}, caller={normalized_caller}"
        )
        greeting = (
            tenant.greeting_message.strip()
            or f"Namaste! Thank you for calling {tenant.business_name}. How may I help you today?"
        )
        await task.queue_frames([TTSSpeakFrame(greeting)])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport_obj, client):
        logger.info(f"[{tenant.slug}] Call disconnected: call_uuid={resolved_call_id}")
        await _finalize_once()
        await task.cancel()

    runner = PipelineRunner(handle_sigint=False)
    try:
        await runner.run(task)
    finally:
        await _finalize_once()
