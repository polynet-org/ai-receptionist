"""Multi-tenant PostgreSQL/SQLite ORM models shared with `voice_engine/`."""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


def default_working_hours() -> dict:
    return {
        "mon": {"open": "09:00", "close": "19:00"},
        "tue": {"open": "09:00", "close": "19:00"},
        "wed": {"open": "09:00", "close": "19:00"},
        "thu": {"open": "09:00", "close": "19:00"},
        "fri": {"open": "09:00", "close": "19:00"},
        "sat": {"open": "09:00", "close": "18:00"},
        "sun": None,
    }


class Tenant(models.Model):
    """BusinessProfile for each Indian SME customer."""

    class LanguageCode(models.TextChoices):
        EN_IN = "en-IN", "English (India)"
        HI_IN = "hi-IN", "Hindi (India)"
        ML_IN = "ml-IN", "Malayalam (India)"
        TA_IN = "ta-IN", "Tamil (India)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    business_name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=120, unique=True)
    plivo_number = models.CharField(
        max_length=32,
        unique=True,
        db_index=True,
        help_text="E.164 Plivo DID assigned to this business, e.g., +918031008638",
    )
    system_prompt = models.TextField()
    greeting_message = models.TextField(blank=True, default="")
    language_code = models.CharField(
        max_length=16, choices=LanguageCode.choices, default=LanguageCode.EN_IN
    )
    keyterms = models.JSONField(
        default=list,
        blank=True,
        help_text="Indian names & domain terms boosted in Deepgram Nova-3 STT",
    )
    tts_voice = models.CharField(max_length=128, default="aura-2-thalia-en")
    working_hours = models.JSONField(default=default_working_hours, blank=True)
    slot_duration_mins = models.PositiveIntegerField(default=30)
    owner_whatsapp = models.CharField(max_length=32, blank=True, default="")
    monthly_minute_cap = models.PositiveIntegerField(default=500)
    minutes_used_current_cycle = models.FloatField(default=0.0)
    consultation_fee_inr = models.PositiveIntegerField(default=300)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenants"
        ordering = ["business_name"]

    def __str__(self) -> str:
        return f"{self.business_name} ({self.plivo_number})"

    @property
    def usage_percent(self) -> int:
        if not self.monthly_minute_cap:
            return 100
        return min(100, int(round((self.minutes_used_current_cycle / self.monthly_minute_cap) * 100)))


class Appointment(models.Model):
    """Tenant-isolated appointment booking with DB-level anti-double-booking constraint."""

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="appointments", db_index=True
    )
    patient_name = models.CharField(max_length=255)
    caller_phone = models.CharField(max_length=32, db_index=True)
    appointment_date = models.DateField(db_index=True)
    time_slot = models.TimeField()
    service_reason = models.CharField(max_length=255, default="General Consultation")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "appointments"
        ordering = ["-appointment_date", "time_slot"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "appointment_date", "time_slot"],
                condition=Q(status="confirmed"),
                name="uq_appointments_active_slot",
            )
        ]

    def __str__(self) -> str:
        return f"{self.patient_name} @ {self.appointment_date} {self.time_slot}"


class CallLog(models.Model):
    """Tenant-isolated call recording metadata, transcript, and AI summary."""

    class Direction(models.TextChoices):
        INBOUND = "inbound", "Inbound"
        OUTBOUND = "outbound", "Outbound"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="call_logs", db_index=True
    )
    plivo_call_uuid = models.CharField(max_length=128, unique=True)
    caller_phone = models.CharField(max_length=32, db_index=True)
    direction = models.CharField(
        max_length=16, choices=Direction.choices, default=Direction.INBOUND
    )
    duration_seconds = models.PositiveIntegerField(default=0)
    estimated_cost_inr = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    transcript = models.JSONField(default=list, blank=True)
    ai_summary = models.TextField(blank=True, default="")
    booking_created = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "call_logs"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.caller_phone} ({self.duration_seconds}s)"

    @property
    def duration_formatted(self) -> str:
        mins, secs = divmod(self.duration_seconds, 60)
        return f"{mins}m {secs:02d}s"


class UserProfile(models.Model):
    """Role-based access profile binding BusinessOwners to a single Tenant."""

    class Role(models.TextChoices):
        SUPER_ADMIN = "super_admin", "SuperAdmin"
        BUSINESS_OWNER = "business_owner", "BusinessOwner"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile"
    )
    role = models.CharField(
        max_length=20, choices=Role.choices, default=Role.BUSINESS_OWNER
    )
    tenant = models.ForeignKey(
        Tenant, null=True, blank=True, on_delete=models.SET_NULL, related_name="users"
    )

    class Meta:
        db_table = "user_profiles"

    def __str__(self) -> str:
        return f"{self.user.username} ({self.role})"
