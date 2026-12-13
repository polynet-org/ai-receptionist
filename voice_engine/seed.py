"""Seed script for local development and demo Indian SME tenants."""

from __future__ import annotations

import asyncio
import uuid

from voice_engine.config import get_settings
from voice_engine.db import DatabaseManager
from voice_engine.models import DEFAULT_WORKING_HOURS, TenantConfig


SAMPLE_TENANTS = [
    TenantConfig(
        id=str(uuid.uuid4()),
        business_name="CarePlus Dental Clinic",
        slug="careplus-dental-clinic",
        plivo_number="+918031008638",
        system_prompt=(
            "You are Priya, the AI receptionist for CarePlus Dental Clinic in Thiruvananthapuram. "
            "Help callers check available dentist slots, book appointments, or cancel bookings."
        ),
        greeting_message=(
            "Namaste! Thank you for calling CarePlus Dental Clinic. How may I help you today?"
        ),
        language_code="en-IN",
        keyterms=["CarePlus", "Thiruvananthapuram", "Ananthakrishnan", "Meenakshi", "scaling"],
        tts_voice="aura-2-thalia-en",
        working_hours=dict(DEFAULT_WORKING_HOURS),
        slot_duration_mins=30,
        owner_whatsapp="+919876543210",
        monthly_minute_cap=500,
        consultation_fee_inr=300,
    ),
    TenantConfig(
        id=str(uuid.uuid4()),
        business_name="Aura Luxury Salon & Spa",
        slug="aura-luxury-salon",
        plivo_number="+918031008639",
        system_prompt=(
            "You are Ananya, the receptionist at Aura Luxury Salon in Indiranagar, Bengaluru. "
            "Help callers book haircuts, facials, bridal trials, or spa sessions."
        ),
        greeting_message=(
            "Hello and welcome to Aura Luxury Salon! How can I assist you with your booking today?"
        ),
        language_code="en-IN",
        keyterms=["Indiranagar", "keratin", "balayage", "pedicure", "Roshni", "Karthik"],
        tts_voice="aura-2-thalia-en",
        working_hours={
            "mon": {"open": "10:00", "close": "21:00"},
            "tue": {"open": "10:00", "close": "21:00"},
            "wed": {"open": "10:00", "close": "21:00"},
            "thu": {"open": "10:00", "close": "21:00"},
            "fri": {"open": "10:00", "close": "21:00"},
            "sat": {"open": "09:30", "close": "21:30"},
            "sun": {"open": "10:00", "close": "20:00"},
        },
        slot_duration_mins=45,
        owner_whatsapp="+919876543211",
        monthly_minute_cap=750,
        consultation_fee_inr=800,
    ),
]


async def main() -> None:
    db = DatabaseManager(get_settings())
    await db.init()
    for tenant in SAMPLE_TENANTS:
        existing = await db.get_tenant_by_phone(tenant.plivo_number)
        if not existing:
            await db.upsert_tenant(tenant)
            print(f"Seeded tenant: {tenant.business_name} ({tenant.plivo_number})")
        else:
            print(f"Tenant already exists: {existing.business_name} ({existing.plivo_number})")
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
