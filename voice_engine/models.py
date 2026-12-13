"""Domain models and optional SQLAlchemy ORM mappings for the voice engine.

Table names (`tenants`, `appointments`, `call_logs`) and column types are kept
100% aligned with the Django ORM models in `dashboard/core/models.py`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

DEFAULT_WORKING_HOURS: dict[str, dict[str, str] | None] = {
    "mon": {"open": "09:00", "close": "19:00"},
    "tue": {"open": "09:00", "close": "19:00"},
    "wed": {"open": "09:00", "close": "19:00"},
    "thu": {"open": "09:00", "close": "19:00"},
    "fri": {"open": "09:00", "close": "19:00"},
    "sat": {"open": "09:00", "close": "18:00"},
    "sun": None,
}


def normalize_phone(phone: str | None) -> str:
    """Normalize phone numbers into E.164 format (defaulting 10-digit numbers to +91)."""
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


def canonical_uuid(value: str | uuid.UUID) -> str:
    """Return hyphenated lowercase UUID string."""
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(uuid.UUID(str(value)))


def sqlite_uuid(value: str | uuid.UUID) -> str:
    """Return 32-char lowercase hex UUID matching Django's SQLite UUIDField."""
    if isinstance(value, uuid.UUID):
        return value.hex
    return uuid.UUID(str(value)).hex


@dataclass
class TenantConfig:
    """Multi-tenant business profile and voice AI configuration."""

    id: str
    business_name: str
    slug: str
    plivo_number: str
    system_prompt: str
    greeting_message: str
    language_code: str = "en-IN"
    keyterms: list[str] = field(default_factory=list)
    tts_voice: str = "aura-2-thalia-en"
    working_hours: dict[str, dict[str, str] | None] = field(
        default_factory=lambda: dict(DEFAULT_WORKING_HOURS)
    )
    slot_duration_mins: int = 30
    owner_whatsapp: str = ""
    monthly_minute_cap: int = 500
    minutes_used_current_cycle: float = 0.0
    consultation_fee_inr: int = 300
    is_active: bool = True

    @property
    def has_quota_remaining(self) -> bool:
        return self.is_active and self.minutes_used_current_cycle < float(self.monthly_minute_cap)

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "business_name": self.business_name,
            "slug": self.slug,
            "plivo_number": self.plivo_number,
            "system_prompt": self.system_prompt,
            "greeting_message": self.greeting_message,
            "language_code": self.language_code,
            "keyterms": self.keyterms,
            "tts_voice": self.tts_voice,
            "working_hours": self.working_hours,
            "slot_duration_mins": self.slot_duration_mins,
            "owner_whatsapp": self.owner_whatsapp,
            "monthly_minute_cap": self.monthly_minute_cap,
            "minutes_used_current_cycle": self.minutes_used_current_cycle,
            "consultation_fee_inr": self.consultation_fee_inr,
            "is_active": self.is_active,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TenantConfig":
        return cls(
            id=canonical_uuid(data["id"]),
            business_name=data["business_name"],
            slug=data["slug"],
            plivo_number=normalize_phone(data["plivo_number"]),
            system_prompt=data["system_prompt"],
            greeting_message=data.get("greeting_message") or "",
            language_code=data.get("language_code") or "en-IN",
            keyterms=list(data.get("keyterms") or []),
            tts_voice=data.get("tts_voice") or "aura-2-thalia-en",
            working_hours=dict(data.get("working_hours") or DEFAULT_WORKING_HOURS),
            slot_duration_mins=int(data.get("slot_duration_mins") or 30),
            owner_whatsapp=normalize_phone(data.get("owner_whatsapp") or ""),
            monthly_minute_cap=int(data.get("monthly_minute_cap") or 500),
            minutes_used_current_cycle=float(data.get("minutes_used_current_cycle") or 0.0),
            consultation_fee_inr=int(data.get("consultation_fee_inr") or 300),
            is_active=bool(data.get("is_active", True)),
        )


@dataclass
class AppointmentRecord:
    """Tenant-isolated appointment record."""

    id: str
    tenant_id: str
    patient_name: str
    caller_phone: str
    appointment_date: date
    time_slot: time
    service_reason: str
    status: str = "confirmed"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class CallLogRecord:
    """Tenant-isolated call log with transcript and AI summary."""

    id: str
    tenant_id: str
    plivo_call_uuid: str
    caller_phone: str
    direction: str
    duration_seconds: int
    estimated_cost_inr: Decimal
    transcript: list[dict[str, str]]
    ai_summary: str = ""
    booking_created: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# Optional SQLAlchemy 2.0 declarative models (used when SQLAlchemy is installed)
try:
    from sqlalchemy import (
        JSON,
        Boolean,
        Date,
        DateTime,
        Float,
        ForeignKey,
        Index,
        Integer,
        Numeric,
        String,
        Text,
        Time,
        text,
    )
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

    class Base(DeclarativeBase):
        pass

    class TenantORM(Base):
        __tablename__ = "tenants"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        business_name: Mapped[str] = mapped_column(String(255), nullable=False)
        slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
        plivo_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
        system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
        greeting_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
        language_code: Mapped[str] = mapped_column(String(16), nullable=False, default="en-IN")
        keyterms: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
        tts_voice: Mapped[str] = mapped_column(String(128), nullable=False, default="aura-2-thalia-en")
        working_hours: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
        slot_duration_mins: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
        owner_whatsapp: Mapped[str] = mapped_column(String(32), nullable=False, default="")
        monthly_minute_cap: Mapped[int] = mapped_column(Integer, nullable=False, default=500)
        minutes_used_current_cycle: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
        consultation_fee_inr: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
        is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
        created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
        updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    class AppointmentORM(Base):
        __tablename__ = "appointments"
        __table_args__ = (
            Index(
                "uq_appointments_active_slot",
                "tenant_id",
                "appointment_date",
                "time_slot",
                unique=True,
                sqlite_where=text("status = 'confirmed'"),
                postgresql_where=text("status = 'confirmed'"),
            ),
        )

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        tenant_id: Mapped[str] = mapped_column(
            String(36), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
        )
        patient_name: Mapped[str] = mapped_column(String(255), nullable=False)
        caller_phone: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
        appointment_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
        time_slot: Mapped[time] = mapped_column(Time, nullable=False)
        service_reason: Mapped[str] = mapped_column(String(255), nullable=False, default="General Consultation")
        status: Mapped[str] = mapped_column(String(20), nullable=False, default="confirmed")
        created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    class CallLogORM(Base):
        __tablename__ = "call_logs"

        id: Mapped[str] = mapped_column(String(36), primary_key=True)
        tenant_id: Mapped[str] = mapped_column(
            String(36), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
        )
        plivo_call_uuid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
        caller_phone: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
        direction: Mapped[str] = mapped_column(String(16), nullable=False, default="inbound")
        duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
        estimated_cost_inr: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=Decimal("0.00"))
        transcript: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
        ai_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
        booking_created: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
        created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    HAS_SQLALCHEMY = True
except ImportError:  # pragma: no cover - local venv fallback
    HAS_SQLALCHEMY = False
