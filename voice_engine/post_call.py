"""Post-call lifecycle: usage metering, CallLog persistence, Celery dispatch,
Groq AI summarization, and WhatsApp Cloud API / Plivo SMS notifications.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
from groq import AsyncGroq
from loguru import logger

from voice_engine.cache import TenantCache
from voice_engine.config import Settings, get_settings
from voice_engine.db import DatabaseManager
from voice_engine.models import CallLogRecord, normalize_phone
from voice_engine.tools import CallSessionState


def extract_clean_transcript(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract user/assistant dialogue turns from Pipecat LLMContext messages."""
    turns: list[dict[str, str]] = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for msg in messages:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            text_parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            text = " ".join(p for p in text_parts if p).strip()
        else:
            text = str(content or "").strip()
        if not text:
            continue
        turns.append(
            {
                "role": role,
                "content": text,
                "timestamp": str(msg.get("timestamp") or now_iso),
            }
        )
    return turns


async def generate_ai_summary(
    transcript: list[dict[str, str]],
    business_name: str,
    booking_created: bool,
    settings: Settings,
) -> str:
    """Generate a concise 2-sentence summary of the call using Groq."""
    if not transcript:
        return "Caller connected briefly without leaving a spoken request."

    dialogue = "\n".join(f"{t['role'].title()}: {t['content']}" for t in transcript[-24:])
    if not settings.groq_api_key:
        return f"Call handled for {business_name}. Booking created: {'Yes' if booking_created else 'No'}."

    client = AsyncGroq(api_key=settings.groq_api_key)
    try:
        resp = await client.chat.completions.create(
            model=settings.groq_summary_model,
            temperature=0.2,
            max_tokens=140,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Summarize this receptionist phone call in exactly 2 concise sentences "
                        "for the business owner. Include caller intent, name if mentioned, and "
                        "whether an appointment was booked or cancelled."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Business: {business_name}\nBooking created: {booking_created}\n\n{dialogue}",
                },
            ],
        )
        summary = (resp.choices[0].message.content or "").strip()
        return summary or f"Call completed for {business_name}."
    except Exception as exc:
        logger.warning(f"Groq summary generation failed: {exc}")
        return f"Call completed for {business_name} ({len(transcript)} turns)."


async def send_whatsapp_message(
    to_phone: str,
    body_text: str,
    settings: Settings,
) -> bool:
    """Send a WhatsApp text message via Meta WhatsApp Cloud API."""
    if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
        return False

    recipient = normalize_phone(to_phone).lstrip("+")
    if not recipient:
        return False

    url = (
        f"https://graph.facebook.com/{settings.whatsapp_api_version}/"
        f"{settings.whatsapp_phone_number_id}/messages"
    )
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "text",
        "text": {"preview_url": False, "body": body_text},
    }
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_access_token}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code in (200, 201):
                logger.info(f"WhatsApp message sent to +{recipient}")
                return True
            logger.warning(f"WhatsApp API error {resp.status_code}: {resp.text}")
            return False
    except Exception as exc:
        logger.warning(f"WhatsApp dispatch failed: {exc}")
        return False


async def send_plivo_sms(
    src_phone: str,
    dst_phone: str,
    text: str,
    settings: Settings,
) -> bool:
    """Fallback notification via Plivo SMS API when WhatsApp Cloud API is unconfigured."""
    if not settings.plivo_auth_id or not settings.plivo_auth_token:
        return False
    src = normalize_phone(src_phone)
    dst = normalize_phone(dst_phone)
    if not src or not dst or dst == "+unknown":
        return False

    url = f"https://api.plivo.com/v1/Account/{settings.plivo_auth_id}/Message/"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                url,
                auth=(settings.plivo_auth_id, settings.plivo_auth_token),
                json={"src": src, "dst": dst, "text": text[:480]},
            )
            if resp.status_code in (200, 201, 202):
                logger.info(f"Plivo SMS sent to {dst}")
                return True
            logger.warning(f"Plivo SMS error {resp.status_code}: {resp.text}")
            return False
    except Exception as exc:
        logger.warning(f"Plivo SMS dispatch failed: {exc}")
        return False


async def notify_recipient(
    *,
    recipient_phone: str,
    sender_plivo_number: str,
    message: str,
    settings: Settings,
) -> str:
    """Try WhatsApp Cloud API first, then Plivo SMS fallback."""
    if await send_whatsapp_message(recipient_phone, message, settings):
        return "whatsapp"
    if await send_plivo_sms(sender_plivo_number, recipient_phone, message, settings):
        return "sms"
    logger.debug(f"Notification skipped (no WhatsApp/Plivo messaging credentials) for {recipient_phone}")
    return "skipped"


async def run_post_call_enrichment(
    *,
    db: DatabaseManager,
    call_log_id: str,
    state: CallSessionState,
    transcript: list[dict[str, str]],
    duration_seconds: int,
    settings: Settings,
) -> None:
    """Async post-call worker fallback (mirrors Celery `process_post_call_task`)."""
    summary = await generate_ai_summary(
        transcript=transcript,
        business_name=state.tenant.business_name,
        booking_created=state.booking_created,
        settings=settings,
    )
    await db.update_call_summary(
        tenant_id=state.tenant.id,
        call_log_id=call_log_id,
        ai_summary=summary,
    )

    if state.booking_created and state.caller_phone and state.latest_booking:
        b = state.latest_booking
        caller_msg = (
            f"Namaste {b.get('patient_name', 'there')}! Your appointment at "
            f"{state.tenant.business_name} is confirmed for {b.get('date')} at "
            f"{b.get('time_slot')} ({b.get('service_reason')}). "
            f"Confirmation ID: {b.get('confirmation_id')}."
        )
        await notify_recipient(
            recipient_phone=state.caller_phone,
            sender_plivo_number=state.tenant.plivo_number,
            message=caller_msg,
            settings=settings,
        )

    if state.tenant.owner_whatsapp:
        owner_msg = (
            f"[{state.tenant.business_name}] Call from {state.caller_phone or 'Unknown'} "
            f"({duration_seconds}s): {summary}"
        )
        await notify_recipient(
            recipient_phone=state.tenant.owner_whatsapp,
            sender_plivo_number=state.tenant.plivo_number,
            message=owner_msg,
            settings=settings,
        )


def _try_enqueue_celery(
    *,
    call_log_id: str,
    tenant_id: str,
    latest_booking: dict[str, str],
    settings: Settings,
) -> bool:
    """Dispatch `core.tasks.process_post_call_task` to Celery if broker & package exist."""
    if not settings.celery_broker_url:
        return False
    try:
        from celery import Celery

        app = Celery(broker=settings.celery_broker_url)
        app.send_task(
            "core.tasks.process_post_call_task",
            kwargs={
                "call_log_id": call_log_id,
                "tenant_id": tenant_id,
                "latest_booking": latest_booking,
            },
        )
        logger.info(f"Enqueued Celery post-call task for call_log={call_log_id}")
        return True
    except Exception as exc:
        logger.debug(f"Celery enqueue unavailable ({exc}); running async in-process enrichment")
        return False


async def finalize_call(
    *,
    db: DatabaseManager,
    cache: TenantCache,
    state: CallSessionState,
    messages: list[dict[str, Any]],
    started_at_monotonic: float,
    ended_at_monotonic: float,
    settings: Settings | None = None,
) -> CallLogRecord:
    """Persist CallLog, update monthly minute quota, invalidate cache, and trigger notifications."""
    cfg = settings or get_settings()
    duration_seconds = max(1, int(round(ended_at_monotonic - started_at_monotonic)))
    duration_minutes = duration_seconds / 60.0
    estimated_cost = Decimal(str(round(duration_minutes * cfg.voice_cost_per_min_inr, 2)))
    transcript = extract_clean_transcript(messages)

    call_log = CallLogRecord(
        id=str(uuid.uuid4()),
        tenant_id=state.tenant.id,
        plivo_call_uuid=state.plivo_call_uuid or f"ws-{uuid.uuid4().hex[:12]}",
        caller_phone=state.caller_phone or "unknown",
        direction=state.direction,
        duration_seconds=duration_seconds,
        estimated_cost_inr=estimated_cost,
        transcript=transcript,
        ai_summary="",
        booking_created=state.booking_created,
    )

    await db.create_call_log(call_log)
    new_total_mins = await db.increment_tenant_minutes(state.tenant.id, duration_minutes)
    await cache.invalidate(plivo_number=state.tenant.plivo_number, tenant_id=state.tenant.id)
    logger.info(
        f"[{state.tenant.slug}] Call finalized: uuid={call_log.plivo_call_uuid}, "
        f"duration={duration_seconds}s, booking={state.booking_created}, "
        f"cycle_minutes={new_total_mins:.2f}/{state.tenant.monthly_minute_cap}"
    )

    enqueued = _try_enqueue_celery(
        call_log_id=call_log.id,
        tenant_id=state.tenant.id,
        latest_booking=state.latest_booking,
        settings=cfg,
    )
    if not enqueued:
        asyncio.create_task(
            run_post_call_enrichment(
                db=db,
                call_log_id=call_log.id,
                state=state,
                transcript=transcript,
                duration_seconds=duration_seconds,
                settings=cfg,
            )
        )

    return call_log
