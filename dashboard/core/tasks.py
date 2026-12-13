"""Celery background tasks for post-call AI summarization and WhatsApp/SMS alerts."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from celery import shared_task
from django.conf import settings
from groq import Groq

from core.models import CallLog, Tenant
from core.services import normalize_phone

logger = logging.getLogger(__name__)


def _generate_summary(transcript: list[dict[str, Any]], business_name: str, booking_created: bool) -> str:
    if not transcript:
        return "Caller connected briefly without leaving a spoken request."
    dialogue = "\n".join(
        f"{t.get('role', 'speaker').title()}: {t.get('content', '')}" for t in transcript[-24:]
    )
    if not settings.GROQ_API_KEY:
        return f"Call handled for {business_name}. Booking created: {'Yes' if booking_created else 'No'}."

    try:
        client = Groq(api_key=settings.GROQ_API_KEY)
        resp = client.chat.completions.create(
            model=settings.GROQ_SUMMARY_MODEL,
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
        return (resp.choices[0].message.content or "").strip() or f"Call completed for {business_name}."
    except Exception as exc:
        logger.warning("Groq Celery summary failed: %s", exc)
        return f"Call completed for {business_name} ({len(transcript)} turns)."


def _dispatch_whatsapp_or_sms(*, to_phone: str, from_plivo: str, text: str) -> str:
    recipient = normalize_phone(to_phone)
    if not recipient or recipient == "+unknown":
        return "skipped"

    if settings.WHATSAPP_ACCESS_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID:
        url = (
            f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION}/"
            f"{settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
        )
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient.lstrip("+"),
            "type": "text",
            "text": {"preview_url": False, "body": text},
        }
        try:
            resp = httpx.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"},
                timeout=10.0,
            )
            if resp.status_code in (200, 201):
                return "whatsapp"
        except Exception as exc:
            logger.warning("WhatsApp dispatch error: %s", exc)

    if settings.PLIVO_AUTH_ID and settings.PLIVO_AUTH_TOKEN:
        try:
            resp = httpx.post(
                f"https://api.plivo.com/v1/Account/{settings.PLIVO_AUTH_ID}/Message/",
                auth=(settings.PLIVO_AUTH_ID, settings.PLIVO_AUTH_TOKEN),
                json={"src": normalize_phone(from_plivo), "dst": recipient, "text": text[:480]},
                timeout=10.0,
            )
            if resp.status_code in (200, 201, 202):
                return "sms"
        except Exception as exc:
            logger.warning("Plivo SMS dispatch error: %s", exc)
    return "skipped"


@shared_task(name="core.tasks.process_post_call_task", bind=True, max_retries=2)
def process_post_call_task(
    self,
    *,
    call_log_id: str,
    tenant_id: str,
    latest_booking: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Generate 2-sentence AI summary and notify caller & business owner."""
    call_log = CallLog.objects.select_related("tenant").filter(
        id=call_log_id, tenant_id=tenant_id
    ).first()
    if not call_log:
        logger.warning("CallLog %s not found for tenant %s", call_log_id, tenant_id)
        return {"ok": False, "reason": "not_found"}

    tenant: Tenant = call_log.tenant
    summary = _generate_summary(
        transcript=call_log.transcript or [],
        business_name=tenant.business_name,
        booking_created=call_log.booking_created,
    )
    call_log.ai_summary = summary
    call_log.save(update_fields=["ai_summary"])

    caller_channel = "skipped"
    if call_log.booking_created and latest_booking and call_log.caller_phone:
        caller_msg = (
            f"Namaste {latest_booking.get('patient_name', 'there')}! Your appointment at "
            f"{tenant.business_name} is confirmed for {latest_booking.get('date')} at "
            f"{latest_booking.get('time_slot')} ({latest_booking.get('service_reason')}). "
            f"Confirmation ID: {latest_booking.get('confirmation_id')}."
        )
        caller_channel = _dispatch_whatsapp_or_sms(
            to_phone=call_log.caller_phone,
            from_plivo=tenant.plivo_number,
            text=caller_msg,
        )

    owner_channel = "skipped"
    if tenant.owner_whatsapp:
        owner_msg = (
            f"[{tenant.business_name}] Call from {call_log.caller_phone} "
            f"({call_log.duration_seconds}s): {summary}"
        )
        owner_channel = _dispatch_whatsapp_or_sms(
            to_phone=tenant.owner_whatsapp,
            from_plivo=tenant.plivo_number,
            text=owner_msg,
        )

    return {
        "ok": True,
        "call_log_id": str(call_log.id),
        "caller_channel": caller_channel,
        "owner_channel": owner_channel,
    }
