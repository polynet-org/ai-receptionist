"""LLM tool definitions, spoken-audio system prompt builder, and appointment logic."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams, LLMService

from voice_engine.db import DatabaseManager, SlotUnavailableError
from voice_engine.models import TenantConfig, normalize_phone

IST = ZoneInfo("Asia/Kolkata")
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass
class CallSessionState:
    """Mutable per-call state shared between tool calls and post-call lifecycle."""

    tenant: TenantConfig
    caller_phone: str
    plivo_call_uuid: str
    direction: str = "inbound"
    booking_created: bool = False
    latest_booking: dict[str, str] = field(default_factory=dict)


def parse_date_str(date_str: str) -> date:
    """Parse YYYY-MM-DD (or common relative keywords) into a `date`."""
    cleaned = (date_str or "").strip().lower()
    today_ist = datetime.now(IST).date()
    if cleaned in ("today", "aaj"):
        return today_ist
    if cleaned in ("tomorrow", "kal"):
        return today_ist + timedelta(days=1)
    return date.fromisoformat(cleaned[:10])


def parse_time_str(time_str: str) -> time:
    """Parse `HH:MM`, `HH:MM:SS`, or `10:30 AM` / `2 PM` into a `time`."""
    cleaned = (time_str or "").strip().upper()
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(cleaned, fmt).time().replace(second=0, microsecond=0)
        except ValueError:
            continue
    match = re.match(r"^(\d{1,2})[:.](\d{2})$", cleaned)
    if match:
        return time(int(match.group(1)), int(match.group(2)))
    raise ValueError(f"Unrecognized time format: {time_str!r}")


def generate_slots_for_day(tenant: TenantConfig, target_date: date) -> list[str]:
    """Generate `HH:MM` candidate slots within `tenant.working_hours` for `target_date`."""
    weekday_key = WEEKDAY_KEYS[target_date.weekday()]
    hours = (tenant.working_hours or {}).get(weekday_key)
    if not hours or not hours.get("open") or not hours.get("close"):
        return []

    open_t = parse_time_str(hours["open"])
    close_t = parse_time_str(hours["close"])
    duration = max(10, int(tenant.slot_duration_mins or 30))

    cursor = datetime.combine(target_date, open_t)
    end_dt = datetime.combine(target_date, close_t)
    now_ist = datetime.now(IST).replace(tzinfo=None)

    slots: list[str] = []
    while cursor + timedelta(minutes=duration) <= end_dt:
        if target_date > now_ist.date() or cursor > now_ist + timedelta(minutes=15):
            slots.append(cursor.strftime("%H:%M"))
        cursor += timedelta(minutes=duration)
    return slots


def build_system_prompt(tenant: TenantConfig, caller_phone: str) -> str:
    """Construct the tenant-specific system prompt with strict spoken-audio rules."""
    now_ist = datetime.now(IST)
    hours_summary = []
    for key in WEEKDAY_KEYS:
        val = (tenant.working_hours or {}).get(key)
        if val and val.get("open") and val.get("close"):
            hours_summary.append(f"{key.title()}: {val['open']}-{val['close']}")
        else:
            hours_summary.append(f"{key.title()}: Closed")

    language_instruction = {
        "ml-IN": "Speak naturally in Malayalam (or simple Manglish if the caller mixes English).",
        "hi-IN": "Speak naturally in Hindi (or simple Hinglish if the caller mixes English).",
        "ta-IN": "Speak naturally in Tamil (or simple Tanglish if the caller mixes English).",
    }.get(tenant.language_code, "Speak naturally in warm Indian English.")

    return (
        f"{tenant.system_prompt.strip()}\n\n"
        f"Business Details:\n"
        f"- Business Name: {tenant.business_name}\n"
        f"- Primary Language: {tenant.language_code} ({language_instruction})\n"
        f"- Consultation Fee: {tenant.consultation_fee_inr} rupees\n"
        f"- Slot Duration: {tenant.slot_duration_mins} minutes\n"
        f"- Working Hours: {', '.join(hours_summary)}\n"
        f"- Current Date & Time (IST): {now_ist.strftime('%Y-%m-%d (%A), %I:%M %p')}\n"
        f"- Caller Phone: {caller_phone or 'Unknown'}\n\n"
        f"CRITICAL SPOKEN-AUDIO RULES:\n"
        f"1. Keep every response under 2 short, natural spoken sentences.\n"
        f"2. Never output markdown, asterisks, bullet points, numbered lists, or emojis.\n"
        f"3. Speak times clearly in 12-hour format (e.g., ten thirty AM, four PM).\n"
        f"4. When a caller gives an Indian name, politely repeat it back to confirm; if it is unclear, ask them to spell it.\n"
        f"5. Always call `check_available_slots` before promising a slot, and call `book_appointment` only after confirming patient name, date, time, and reason.\n"
        f"6. You already know the caller's phone number ({caller_phone or 'on file'}); do not ask them to repeat it unless unknown."
    )


class AppointmentToolExecutor:
    """Pure async business logic for appointment tools (easily testable standalone)."""

    def __init__(self, db: DatabaseManager, state: CallSessionState):
        self._db = db
        self._state = state

    async def check_available_slots(self, date_str: str) -> dict[str, Any]:
        try:
            target_date = parse_date_str(date_str)
        except ValueError:
            return {
                "ok": False,
                "error": "Invalid date format. Please ask the caller for a clear date like YYYY-MM-DD.",
                "available_slots": [],
            }

        today_ist = datetime.now(IST).date()
        if target_date < today_ist:
            return {
                "ok": False,
                "date": target_date.isoformat(),
                "error": "That date is in the past.",
                "available_slots": [],
            }

        all_slots = generate_slots_for_day(self._state.tenant, target_date)
        if not all_slots:
            return {
                "ok": True,
                "date": target_date.isoformat(),
                "weekday": target_date.strftime("%A"),
                "closed": True,
                "available_slots": [],
                "message": "The clinic or business is closed on this day.",
            }

        booked = await self._db.list_booked_slots(self._state.tenant.id, target_date)
        available = [slot for slot in all_slots if slot not in booked]
        return {
            "ok": True,
            "date": target_date.isoformat(),
            "weekday": target_date.strftime("%A"),
            "closed": False,
            "available_slots": available,
        }

    async def book_appointment(
        self,
        *,
        patient_name: str,
        date_str: str,
        time_slot: str,
        service_reason: str,
    ) -> dict[str, Any]:
        try:
            target_date = parse_date_str(date_str)
            slot_time = parse_time_str(time_slot)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        valid_slots = generate_slots_for_day(self._state.tenant, target_date)
        slot_hhmm = slot_time.strftime("%H:%M")
        if slot_hhmm not in valid_slots:
            return {
                "ok": False,
                "error": f"Slot {slot_hhmm} is outside working hours or not on the {self._state.tenant.slot_duration_mins}-minute schedule.",
                "suggested_slots": valid_slots[:5],
            }

        caller_phone = self._state.caller_phone or "unknown"
        try:
            record = await self._db.create_appointment(
                tenant_id=self._state.tenant.id,
                patient_name=patient_name,
                caller_phone=caller_phone,
                appointment_date=target_date,
                time_slot=slot_time,
                service_reason=service_reason,
            )
        except SlotUnavailableError:
            booked = await self._db.list_booked_slots(self._state.tenant.id, target_date)
            alternatives = [s for s in valid_slots if s not in booked][:4]
            return {
                "ok": False,
                "error": f"The {slot_hhmm} slot on {target_date.isoformat()} was just taken.",
                "alternative_slots": alternatives,
            }

        self._state.booking_created = True
        self._state.latest_booking = {
            "confirmation_id": record.id[:8].upper(),
            "appointment_id": record.id,
            "patient_name": record.patient_name,
            "date": record.appointment_date.isoformat(),
            "time_slot": record.time_slot.strftime("%H:%M"),
            "service_reason": record.service_reason,
        }
        return {
            "ok": True,
            "confirmation_id": record.id[:8].upper(),
            "appointment_id": record.id,
            "patient_name": record.patient_name,
            "caller_phone": record.caller_phone,
            "date": record.appointment_date.isoformat(),
            "time_slot": record.time_slot.strftime("%H:%M"),
            "service_reason": record.service_reason,
            "status": "confirmed",
        }

    async def cancel_appointment(self, *, caller_phone: str, date_str: str) -> dict[str, Any]:
        try:
            target_date = parse_date_str(date_str)
        except ValueError:
            return {"ok": False, "error": "Invalid date format."}

        effective_phone = normalize_phone(caller_phone) or self._state.caller_phone
        if not effective_phone:
            return {"ok": False, "error": "Caller phone number is required to cancel."}

        cancelled = await self._db.cancel_appointment(
            tenant_id=self._state.tenant.id,
            caller_phone=effective_phone,
            appointment_date=target_date,
        )
        if not cancelled:
            return {
                "ok": False,
                "error": f"No active booking found for {effective_phone} on {target_date.isoformat()}.",
            }
        return {
            "ok": True,
            "appointment_id": cancelled.id,
            "patient_name": cancelled.patient_name,
            "date": cancelled.appointment_date.isoformat(),
            "time_slot": cancelled.time_slot.strftime("%H:%M"),
            "status": "cancelled",
        }


def register_tenant_tools(
    llm: LLMService, db: DatabaseManager, state: CallSessionState
) -> ToolsSchema:
    """Register tenant-scoped appointment tools on GroqLLMService and return ToolsSchema."""
    executor = AppointmentToolExecutor(db, state)

    check_slots_schema = FunctionSchema(
        name="check_available_slots",
        description=(
            "Check open appointment time slots for a specific date (YYYY-MM-DD) within "
            "the business working hours."
        ),
        properties={
            "date": {
                "type": "string",
                "description": "Target appointment date in YYYY-MM-DD format (or 'today'/'tomorrow').",
            }
        },
        required=["date"],
    )

    book_schema = FunctionSchema(
        name="book_appointment",
        description="Book a confirmed appointment slot for the caller.",
        properties={
            "patient_name": {
                "type": "string",
                "description": "Full name of the patient or customer.",
            },
            "date": {
                "type": "string",
                "description": "Appointment date in YYYY-MM-DD format.",
            },
            "time_slot": {
                "type": "string",
                "description": "Requested time slot in 24-hour HH:MM format (e.g. '10:30', '16:00').",
            },
            "service_reason": {
                "type": "string",
                "description": "Short reason for visit (e.g. 'Dental checkup', 'Haircut', 'Demo class').",
            },
        },
        required=["patient_name", "date", "time_slot", "service_reason"],
    )

    cancel_schema = FunctionSchema(
        name="cancel_appointment",
        description="Cancel an existing confirmed appointment for a caller on a given date.",
        properties={
            "caller_phone": {
                "type": "string",
                "description": "Caller's phone number in E.164 format (or pass session caller phone).",
            },
            "date": {
                "type": "string",
                "description": "Appointment date in YYYY-MM-DD format.",
            },
        },
        required=["caller_phone", "date"],
    )

    async def _handle_check_slots(params: FunctionCallParams) -> None:
        date_arg = str(params.arguments.get("date", ""))
        logger.info(f"[{state.tenant.slug}] tool check_available_slots(date={date_arg})")
        result = await executor.check_available_slots(date_arg)
        await params.result_callback(result)

    async def _handle_book_appointment(params: FunctionCallParams) -> None:
        args = params.arguments
        logger.info(f"[{state.tenant.slug}] tool book_appointment(args={dict(args)})")
        result = await executor.book_appointment(
            patient_name=str(args.get("patient_name", "")),
            date_str=str(args.get("date", "")),
            time_slot=str(args.get("time_slot", "")),
            service_reason=str(args.get("service_reason", "Consultation")),
        )
        await params.result_callback(result)

    async def _handle_cancel_appointment(params: FunctionCallParams) -> None:
        args = params.arguments
        logger.info(f"[{state.tenant.slug}] tool cancel_appointment(args={dict(args)})")
        result = await executor.cancel_appointment(
            caller_phone=str(args.get("caller_phone") or state.caller_phone),
            date_str=str(args.get("date", "")),
        )
        await params.result_callback(result)

    llm.register_function("check_available_slots", _handle_check_slots)
    llm.register_function("book_appointment", _handle_book_appointment)
    llm.register_function("cancel_appointment", _handle_cancel_appointment)

    return ToolsSchema(standard_tools=[check_slots_schema, book_schema, cancel_schema])
