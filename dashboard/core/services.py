"""Domain services: cache invalidation, Plivo test calls, and SME seed templates."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import plivo
from django.conf import settings

from core.models import Tenant, default_working_hours

logger = logging.getLogger(__name__)

SEED_TEMPLATES: dict[str, dict[str, Any]] = {
    "dental": {
        "label": "Dental Clinic",
        "business_name": "CarePlus Dental Clinic",
        "language_code": "en-IN",
        "tts_voice": "aura-2-thalia-en",
        "slot_duration_mins": 30,
        "consultation_fee_inr": 300,
        "keyterms": [
            "CarePlus",
            "scaling",
            "root canal",
            "orthodontics",
            "Ananthakrishnan",
            "Meenakshi",
        ],
        "greeting_message": (
            "Namaste! Thank you for calling CarePlus Dental Clinic. "
            "How may I help you today?"
        ),
        "system_prompt": (
            "You are Priya, the polite AI receptionist for CarePlus Dental Clinic. "
            "Help patients check open dentist slots, book appointments, or cancel existing bookings. "
            "Standard consultation fee is 300 rupees."
        ),
        "working_hours": default_working_hours(),
    },
    "salon": {
        "label": "Salon & Spa",
        "business_name": "Aura Luxury Salon & Spa",
        "language_code": "en-IN",
        "tts_voice": "aura-2-thalia-en",
        "slot_duration_mins": 45,
        "consultation_fee_inr": 800,
        "keyterms": ["keratin", "balayage", "bridal", "manicure", "pedicure", "Roshni", "Karthik"],
        "greeting_message": (
            "Hello and welcome to Aura Luxury Salon & Spa! How can I help with your appointment today?"
        ),
        "system_prompt": (
            "You are Ananya, the warm receptionist for Aura Luxury Salon & Spa. "
            "Help callers book haircuts, hair spa, facials, and bridal grooming appointments."
        ),
        "working_hours": {
            "mon": {"open": "10:00", "close": "21:00"},
            "tue": {"open": "10:00", "close": "21:00"},
            "wed": {"open": "10:00", "close": "21:00"},
            "thu": {"open": "10:00", "close": "21:00"},
            "fri": {"open": "10:00", "close": "21:00"},
            "sat": {"open": "09:30", "close": "21:30"},
            "sun": {"open": "10:00", "close": "20:00"},
        },
    },
    "coaching": {
        "label": "Coaching Institute",
        "business_name": "Apex JEE & NEET Academy",
        "language_code": "en-IN",
        "tts_voice": "aura-2-thalia-en",
        "slot_duration_mins": 30,
        "consultation_fee_inr": 500,
        "keyterms": ["JEE", "NEET", "foundation", "scholarship", "counselling", "Srinivas", "Kavya"],
        "greeting_message": (
            "Namaste! Welcome to Apex Academy. Would you like to book a counselling session or demo class?"
        ),
        "system_prompt": (
            "You are Divya, the admissions counsellor at Apex JEE & NEET Academy. "
            "Help students and parents schedule academic counselling or free demo class slots."
        ),
        "working_hours": default_working_hours(),
    },
    "agency": {
        "label": "Service Agency",
        "business_name": "QuickFix Home & Appliance Care",
        "language_code": "en-IN",
        "tts_voice": "aura-2-thalia-en",
        "slot_duration_mins": 60,
        "consultation_fee_inr": 400,
        "keyterms": ["AC servicing", "ro purifier", "washing machine", "technician", "Rajesh", "Vikram"],
        "greeting_message": (
            "Hello, thank you for calling QuickFix Home Care! How can we help you today?"
        ),
        "system_prompt": (
            "You are Aarav, the service coordinator for QuickFix Home & Appliance Care. "
            "Schedule technician visit slots, check availability, or cancel visits politely."
        ),
        "working_hours": default_working_hours(),
    },
}


def normalize_phone(phone: str | None) -> str:
    if not phone:
        return ""
    raw = "".join(ch for ch in phone.strip() if ch.isdigit() or ch == "+")
    if not raw:
        return ""
    if raw.startswith("+"):
        return raw
    if raw.startswith("0") and len(raw) == 11:
        return f"+91{raw[1:]}"
    if len(raw) == 10:
        return f"+91{raw}"
    return f"+{raw}"


def invalidate_voice_cache(tenant: Tenant) -> None:
    """Invalidate Redis tenant cache and notify voice_engine so config updates apply instantly."""
    if settings.REDIS_URL:
        try:
            import redis

            client = redis.from_url(settings.REDIS_URL, socket_connect_timeout=1.0)
            client.delete(
                f"tenant:phone:{normalize_phone(tenant.plivo_number)}",
                f"tenant:id:{tenant.id}",
            )
            client.close()
        except Exception as exc:
            logger.debug("Redis cache invalidation skipped: %s", exc)

    if settings.VOICE_ENGINE_INTERNAL_URL:
        try:
            httpx.post(
                f"{settings.VOICE_ENGINE_INTERNAL_URL}/internal/cache/invalidate",
                json={"plivo_number": tenant.plivo_number, "tenant_id": str(tenant.id)},
                headers={"X-Internal-Token": settings.INTERNAL_API_TOKEN},
                timeout=1.5,
            )
        except Exception as exc:
            logger.debug("Voice engine HTTP cache invalidation skipped: %s", exc)


def trigger_test_call(
    tenant: Tenant,
    target_phone: str,
    public_base_url: str = "",
) -> dict[str, Any]:
    """Initiate an outbound Plivo call from `tenant.plivo_number` to `target_phone`."""
    if not settings.PLIVO_AUTH_ID or not settings.PLIVO_AUTH_TOKEN:
        return {
            "ok": False,
            "error": "PLIVO_AUTH_ID and PLIVO_AUTH_TOKEN must be configured in .env.",
        }

    to_e164 = normalize_phone(target_phone)
    from_e164 = normalize_phone(tenant.plivo_number)
    if not to_e164:
        return {"ok": False, "error": "Please enter a valid phone number (e.g. +919876543210)."}

    base = (public_base_url or settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
    if base.endswith("/answer"):
        base = base[: -len("/answer")]
    if not base or any(local in base for local in ("localhost", "127.0.0.1", "0.0.0.0")):
        return {
            "ok": False,
            "error": (
                "Plivo requires a public HTTPS Answer URL (e.g. https://xxxx.trycloudflare.com). "
                "Start a tunnel to port 8000 and enter the tunnel URL or set PUBLIC_BASE_URL in .env."
            ),
        }

    answer_url = f"{base}/answer"
    try:
        client = plivo.RestClient(settings.PLIVO_AUTH_ID, settings.PLIVO_AUTH_TOKEN)
        response = client.calls.create(
            from_=from_e164,
            to_=to_e164,
            answer_url=answer_url,
            answer_method="POST",
        )
        request_uuid = (
            response.get("request_uuid")
            if isinstance(response, dict)
            else getattr(response, "request_uuid", "")
        )
        return {
            "ok": True,
            "request_uuid": str(request_uuid or ""),
            "from": from_e164,
            "to": to_e164,
            "answer_url": answer_url,
        }
    except Exception as exc:
        logger.warning("Plivo outbound test call failed: %s", exc)
        return {"ok": False, "error": f"{exc} (answer_url={answer_url})"}
