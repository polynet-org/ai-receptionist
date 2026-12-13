"""Management command to bootstrap SuperAdmin, sample SME tenants, and BusinessOwner accounts."""

from __future__ import annotations

from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from core.models import Appointment, CallLog, Tenant, UserProfile
from core.services import SEED_TEMPLATES


class Command(BaseCommand):
    help = "Create demo SuperAdmin, BusinessOwner, Tenant, Appointment, and CallLog records."

    def handle(self, *args, **options):
        User = get_user_model()

        admin_user, created = User.objects.get_or_create(
            username="superadmin",
            defaults={"email": "admin@vaniai.in", "is_staff": True, "is_superuser": True},
        )
        if created:
            admin_user.set_password("Admin@12345")
            admin_user.save()
        UserProfile.objects.get_or_create(
            user=admin_user,
            defaults={"role": UserProfile.Role.SUPER_ADMIN},
        )

        tpl = SEED_TEMPLATES["dental"]
        tenant, _ = Tenant.objects.get_or_create(
            plivo_number="+918031008638",
            defaults={
                "business_name": tpl["business_name"],
                "slug": "careplus-dental-clinic",
                "system_prompt": tpl["system_prompt"],
                "greeting_message": tpl["greeting_message"],
                "language_code": tpl["language_code"],
                "keyterms": tpl["keyterms"],
                "tts_voice": tpl["tts_voice"],
                "working_hours": tpl["working_hours"],
                "slot_duration_mins": tpl["slot_duration_mins"],
                "consultation_fee_inr": tpl["consultation_fee_inr"],
                "owner_whatsapp": "+919876543210",
                "monthly_minute_cap": 500,
                "minutes_used_current_cycle": 42.5,
            },
        )

        owner_user, owner_created = User.objects.get_or_create(
            username="careplus_owner",
            defaults={"email": "owner@careplusdental.in"},
        )
        if owner_created:
            owner_user.set_password("Owner@12345")
            owner_user.save()
        UserProfile.objects.get_or_create(
            user=owner_user,
            defaults={"role": UserProfile.Role.BUSINESS_OWNER, "tenant": tenant},
        )

        tomorrow = date.today() + timedelta(days=1)
        Appointment.objects.get_or_create(
            tenant=tenant,
            appointment_date=tomorrow,
            time_slot=time(10, 30),
            defaults={
                "patient_name": "Arjun Nair",
                "caller_phone": "+919900112233",
                "service_reason": "Dental Scaling & Checkup",
                "status": Appointment.Status.CONFIRMED,
            },
        )

        CallLog.objects.get_or_create(
            plivo_call_uuid="demo-call-0001",
            defaults={
                "tenant": tenant,
                "caller_phone": "+919900112233",
                "direction": CallLog.Direction.INBOUND,
                "duration_seconds": 118,
                "estimated_cost_inr": Decimal("2.46"),
                "booking_created": True,
                "ai_summary": (
                    "Caller Arjun Nair requested a dental scaling appointment for tomorrow morning. "
                    "Booked the 10:30 AM slot and confirmed the 300 INR consultation fee."
                ),
                "transcript": [
                    {"role": "assistant", "content": "Namaste! Thank you for calling CarePlus Dental Clinic. How may I help you today?", "timestamp": "10:02:01"},
                    {"role": "user", "content": "Hi, I need a dental scaling appointment tomorrow morning.", "timestamp": "10:02:07"},
                    {"role": "assistant", "content": "Sure, may I know your good name please?", "timestamp": "10:02:11"},
                    {"role": "user", "content": "Arjun Nair.", "timestamp": "10:02:14"},
                    {"role": "assistant", "content": "Thank you Arjun Nair. We have ten AM and ten thirty AM available tomorrow, which works best?", "timestamp": "10:02:18"},
                    {"role": "user", "content": "Ten thirty AM is great.", "timestamp": "10:02:22"},
                    {"role": "assistant", "content": "Your appointment for dental scaling is confirmed tomorrow at ten thirty AM. Have a great day!", "timestamp": "10:02:27"},
                ],
            },
        )
        self.stdout.write(
            self.style.SUCCESS(
                "Bootstrap complete: superadmin / Admin@12345, careplus_owner / Owner@12345"
            )
        )
