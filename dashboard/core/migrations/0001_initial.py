from __future__ import annotations

import uuid
from decimal import Decimal

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q

import core.models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Tenant",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("business_name", models.CharField(max_length=255)),
                ("slug", models.SlugField(max_length=120, unique=True)),
                ("plivo_number", models.CharField(db_index=True, max_length=32, unique=True)),
                ("system_prompt", models.TextField()),
                ("greeting_message", models.TextField(blank=True, default="")),
                (
                    "language_code",
                    models.CharField(
                        choices=[
                            ("en-IN", "English (India)"),
                            ("hi-IN", "Hindi (India)"),
                            ("ml-IN", "Malayalam (India)"),
                            ("ta-IN", "Tamil (India)"),
                        ],
                        default="en-IN",
                        max_length=16,
                    ),
                ),
                ("keyterms", models.JSONField(blank=True, default=list)),
                ("tts_voice", models.CharField(default="aura-2-thalia-en", max_length=128)),
                ("working_hours", models.JSONField(blank=True, default=core.models.default_working_hours)),
                ("slot_duration_mins", models.PositiveIntegerField(default=30)),
                ("owner_whatsapp", models.CharField(blank=True, default="", max_length=32)),
                ("monthly_minute_cap", models.PositiveIntegerField(default=500)),
                ("minutes_used_current_cycle", models.FloatField(default=0.0)),
                ("consultation_fee_inr", models.PositiveIntegerField(default=300)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "tenants",
                "ordering": ["business_name"],
            },
        ),
        migrations.CreateModel(
            name="Appointment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("patient_name", models.CharField(max_length=255)),
                ("caller_phone", models.CharField(db_index=True, max_length=32)),
                ("appointment_date", models.DateField(db_index=True)),
                ("time_slot", models.TimeField()),
                ("service_reason", models.CharField(default="General Consultation", max_length=255)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("confirmed", "Confirmed"),
                            ("cancelled", "Cancelled"),
                            ("completed", "Completed"),
                        ],
                        default="confirmed",
                        max_length=20,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="appointments",
                        to="core.tenant",
                    ),
                ),
            ],
            options={
                "db_table": "appointments",
                "ordering": ["-appointment_date", "time_slot"],
            },
        ),
        migrations.CreateModel(
            name="CallLog",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("plivo_call_uuid", models.CharField(max_length=128, unique=True)),
                ("caller_phone", models.CharField(db_index=True, max_length=32)),
                (
                    "direction",
                    models.CharField(
                        choices=[("inbound", "Inbound"), ("outbound", "Outbound")],
                        default="inbound",
                        max_length=16,
                    ),
                ),
                ("duration_seconds", models.PositiveIntegerField(default=0)),
                ("estimated_cost_inr", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=10)),
                ("transcript", models.JSONField(blank=True, default=list)),
                ("ai_summary", models.TextField(blank=True, default="")),
                ("booking_created", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="call_logs",
                        to="core.tenant",
                    ),
                ),
            ],
            options={
                "db_table": "call_logs",
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="UserProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "role",
                    models.CharField(
                        choices=[("super_admin", "SuperAdmin"), ("business_owner", "BusinessOwner")],
                        default="business_owner",
                        max_length=20,
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="users",
                        to="core.tenant",
                    ),
                ),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="profile",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"db_table": "user_profiles"},
        ),
        migrations.AddConstraint(
            model_name="appointment",
            constraint=models.UniqueConstraint(
                condition=Q(("status", "confirmed")),
                fields=("tenant", "appointment_date", "time_slot"),
                name="uq_appointments_active_slot",
            ),
        ),
    ]
