"""Modular Speech-to-Text, LLM, and Text-to-Speech provider factory.

Supports:
- Deepgram Nova-3 (`en-IN` with dynamic per-tenant `keyterm` boosting)
- Deepgram Aura-2 (`aura-2-thalia-en` or per-tenant voice, 8kHz linear16 -> Plivo 8kHz mulaw)
- Groq LLM (`openai/gpt-oss-20b` or `qwen/qwen3.8-27b`)
- Modular Sarvam AI (`saaras:v3` / `bulbul:v3`) adapter for `hi-IN`, `ml-IN`, `ta-IN`
  when `SARVAM_API_KEY` and `sarvamai` are available, with graceful Deepgram fallback.
"""

from __future__ import annotations

import importlib.util
from abc import ABC, abstractmethod
from typing import Any

from loguru import logger
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.services.groq.llm import GroqLLMService

from voice_engine.config import Settings
from voice_engine.models import TenantConfig

REGIONAL_LANGUAGES = frozenset({"hi-IN", "ml-IN", "ta-IN"})


class SpeechProviderFactory(ABC):
    """Abstract interface for per-tenant STT / TTS / LLM provider construction."""

    @abstractmethod
    def create_stt(self, tenant: TenantConfig) -> Any:
        """Return a Pipecat STT FrameProcessor configured for the tenant."""

    @abstractmethod
    def create_tts(self, tenant: TenantConfig) -> Any:
        """Return a Pipecat TTS FrameProcessor configured for 8kHz Plivo streaming."""

    @abstractmethod
    def create_llm(
        self, tenant: TenantConfig, *, system_instruction: str | None = None
    ) -> GroqLLMService:
        """Return a Pipecat LLM service configured for tool calling."""


class DeepgramGroqProviderFactory(SpeechProviderFactory):
    """Default low-latency Indian English pipeline (Deepgram Nova-3 + Groq + Aura-2)."""

    def __init__(self, settings: Settings):
        self._settings = settings

    def create_stt(self, tenant: TenantConfig) -> DeepgramSTTService:
        keyterms = [term.strip() for term in (tenant.keyterms or []) if term and term.strip()]
        # Deepgram Nova-3 accepts `en-IN` and `multi` plus `keyterm` boosting.
        language = "en-IN" if tenant.language_code == "en-IN" else "multi"
        stt_settings = DeepgramSTTService.Settings(
            model=self._settings.stt_model,
            language=language,
            smart_format=True,
            interim_results=True,
            punctuate=True,
            keyterm=keyterms if keyterms else None,
        )
        return DeepgramSTTService(
            api_key=self._settings.deepgram_api_key,
            sample_rate=8000,
            settings=stt_settings,
        )

    def create_tts(self, tenant: TenantConfig) -> DeepgramTTSService:
        # PlivoFrameSerializer encodes incoming PCM AudioRawFrame -> 8kHz audio/x-mulaw
        # via g711.pcm_to_ulaw(). Keeping Deepgram output as 8kHz linear16 avoids
        # double-encoding while delivering native 8kHz mulaw frames on the Plivo wire.
        voice = tenant.tts_voice or self._settings.default_tts_voice
        return DeepgramTTSService(
            api_key=self._settings.deepgram_api_key,
            encoding="linear16",
            sample_rate=8000,
            settings=DeepgramTTSService.Settings(voice=voice),
        )

    def create_llm(
        self, tenant: TenantConfig, *, system_instruction: str | None = None
    ) -> GroqLLMService:
        model = self._settings.groq_model
        kwargs: dict[str, Any] = {"model": model}
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        # Disable inline <think> tags on Qwen reasoning models so they are not spoken aloud.
        if "qwen" in model.lower():
            kwargs["reasoning_effort"] = "none"
        return GroqLLMService(
            api_key=self._settings.groq_api_key,
            settings=GroqLLMService.Settings(**kwargs),
        )


class SarvamRegionalProviderFactory(DeepgramGroqProviderFactory):
    """Modular regional Indian language provider using Sarvam AI (`saaras:v3` / `bulbul:v3`)."""

    def create_stt(self, tenant: TenantConfig) -> Any:
        if (
            tenant.language_code in REGIONAL_LANGUAGES
            and self._settings.sarvam_api_key
            and importlib.util.find_spec("sarvamai") is not None
        ):
            from pipecat.services.sarvam.stt import SarvamSTTService

            keyterms = [term.strip() for term in (tenant.keyterms or []) if term and term.strip()]
            logger.info(
                f"Using Sarvam STT (saaras:v3, {tenant.language_code}) for tenant {tenant.slug}"
            )
            return SarvamSTTService(
                api_key=self._settings.sarvam_api_key,
                sample_rate=8000,
                keyterms=keyterms if keyterms else None,
                settings=SarvamSTTService.Settings(
                    model="saaras:v3",
                    language=tenant.language_code,
                ),
            )
        return super().create_stt(tenant)

    def create_tts(self, tenant: TenantConfig) -> Any:
        if (
            tenant.language_code in REGIONAL_LANGUAGES
            and self._settings.sarvam_api_key
            and importlib.util.find_spec("sarvamai") is not None
        ):
            from pipecat.services.sarvam.tts import SarvamTTSService

            # Valid bulbul:v3 speakers: shubh, priya, ritu, neha, kavya, rohan, aditya, etc.
            voice = (
                tenant.tts_voice
                if tenant.tts_voice and not tenant.tts_voice.startswith("aura-")
                else "priya"
            )
            logger.info(
                f"Using Sarvam TTS (bulbul:v3, {tenant.language_code}, voice={voice}) for tenant {tenant.slug}"
            )
            return SarvamTTSService(
                api_key=self._settings.sarvam_api_key,
                sample_rate=8000,
                settings=SarvamTTSService.Settings(
                    model="bulbul:v3",
                    language=tenant.language_code,
                    voice=voice,
                ),
            )
        return super().create_tts(tenant)


def get_provider_factory(tenant: TenantConfig, settings: Settings) -> SpeechProviderFactory:
    """Select the appropriate speech provider factory for a tenant's language."""
    if tenant.language_code in REGIONAL_LANGUAGES:
        return SarvamRegionalProviderFactory(settings)
    return DeepgramGroqProviderFactory(settings)
