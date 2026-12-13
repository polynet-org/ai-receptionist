from __future__ import annotations

from django.contrib import admin

from core.models import Appointment, CallLog, Tenant, UserProfile


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = (
        "business_name",
        "plivo_number",
        "language_code",
        "minutes_used_current_cycle",
        "monthly_minute_cap",
        "is_active",
    )
    search_fields = ("business_name", "plivo_number", "slug")
    list_filter = ("language_code", "is_active")


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = (
        "patient_name",
        "tenant",
        "caller_phone",
        "appointment_date",
        "time_slot",
        "status",
    )
    list_filter = ("status", "appointment_date", "tenant")
    search_fields = ("patient_name", "caller_phone", "service_reason")


@admin.register(CallLog)
class CallLogAdmin(admin.ModelAdmin):
    list_display = (
        "plivo_call_uuid",
        "tenant",
        "caller_phone",
        "direction",
        "duration_seconds",
        "booking_created",
        "created_at",
    )
    list_filter = ("direction", "booking_created", "tenant")
    search_fields = ("plivo_call_uuid", "caller_phone", "ai_summary")


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "tenant")
    list_filter = ("role",)
