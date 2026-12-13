"""Django REST Framework serializers for multi-tenant SaaS endpoints."""

from __future__ import annotations

from rest_framework import serializers

from core.models import Appointment, CallLog, Tenant


class TenantSerializer(serializers.ModelSerializer):
    usage_percent = serializers.IntegerField(read_only=True)

    class Meta:
        model = Tenant
        fields = [
            "id",
            "business_name",
            "slug",
            "plivo_number",
            "system_prompt",
            "greeting_message",
            "language_code",
            "keyterms",
            "tts_voice",
            "working_hours",
            "slot_duration_mins",
            "owner_whatsapp",
            "monthly_minute_cap",
            "minutes_used_current_cycle",
            "consultation_fee_inr",
            "is_active",
            "usage_percent",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "minutes_used_current_cycle", "created_at", "updated_at"]


class AppointmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Appointment
        fields = [
            "id",
            "tenant",
            "patient_name",
            "caller_phone",
            "appointment_date",
            "time_slot",
            "service_reason",
            "status",
            "created_at",
        ]
        read_only_fields = ["id", "tenant", "created_at"]


class CallLogSerializer(serializers.ModelSerializer):
    duration_formatted = serializers.CharField(read_only=True)

    class Meta:
        model = CallLog
        fields = [
            "id",
            "tenant",
            "plivo_call_uuid",
            "caller_phone",
            "direction",
            "duration_seconds",
            "duration_formatted",
            "estimated_cost_inr",
            "transcript",
            "ai_summary",
            "booking_created",
            "created_at",
        ]
        read_only_fields = fields
