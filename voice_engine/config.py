"""Configuration management for the FastAPI/Pipecat voice engine."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    environment: str
    debug: bool
    timezone: str
    public_base_url: str

    database_url: str
    redis_url: str
    celery_broker_url: str

    plivo_auth_id: str
    plivo_auth_token: str
    plivo_default_from: str

    deepgram_api_key: str
    groq_api_key: str
    groq_model: str
    groq_summary_model: str
    sarvam_api_key: str

    stt_model: str
    default_tts_voice: str
    voice_cost_per_min_inr: float
    tenant_cache_ttl_seconds: int

    whatsapp_access_token: str
    whatsapp_phone_number_id: str
    whatsapp_api_version: str
    whatsapp_default_template: str

    internal_api_token: str

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings(
        environment=os.getenv("ENVIRONMENT", "development"),
        debug=os.getenv("DEBUG", "false").lower() in ("1", "true", "yes"),
        timezone=os.getenv("TZ", "Asia/Kolkata"),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "").rstrip("/"),
        database_url=os.getenv("DATABASE_URL", "sqlite:///./ai_receptionist.db"),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        celery_broker_url=os.getenv("CELERY_BROKER_URL", ""),
        plivo_auth_id=os.getenv("PLIVO_AUTH_ID", ""),
        plivo_auth_token=os.getenv("PLIVO_AUTH_TOKEN", ""),
        plivo_default_from=os.getenv("PLIVO_DEFAULT_FROM", ""),
        deepgram_api_key=os.getenv("DEEPGRAM_API_KEY", ""),
        groq_api_key=os.getenv("GROQ_API_KEY", ""),
        groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
        groq_summary_model=os.getenv("GROQ_SUMMARY_MODEL", "openai/gpt-oss-20b"),
        sarvam_api_key=os.getenv("SARVAM_API_KEY", ""),
        stt_model=os.getenv("STT_MODEL", "nova-3"),
        default_tts_voice=os.getenv("DEFAULT_TTS_VOICE", "aura-2-thalia-en"),
        voice_cost_per_min_inr=float(os.getenv("VOICE_COST_PER_MIN_INR", "1.25")),
        tenant_cache_ttl_seconds=int(os.getenv("TENANT_CACHE_TTL_SECONDS", "300")),
        whatsapp_access_token=os.getenv("WHATSAPP_ACCESS_TOKEN", ""),
        whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", ""),
        whatsapp_api_version=os.getenv("WHATSAPP_API_VERSION", "v21.0"),
        whatsapp_default_template=os.getenv("WHATSAPP_DEFAULT_TEMPLATE", "appointment_confirmation"),
        internal_api_token=os.getenv("INTERNAL_API_TOKEN", "dev-internal-token"),
    )
