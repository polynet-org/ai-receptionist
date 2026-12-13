"""Automated verification suite for Phase 1 (`voice_engine/`)."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
import uuid
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from voice_engine.cache import TenantCache
from voice_engine.config import Settings
from voice_engine.db import DatabaseManager
from voice_engine.models import DEFAULT_WORKING_HOURS, TenantConfig
from voice_engine.post_call import finalize_call
from voice_engine.providers import get_provider_factory
from voice_engine.tools import AppointmentToolExecutor, CallSessionState, register_tenant_tools


def _make_settings(db_path: Path) -> Settings:
    return Settings(
        environment="test",
        debug=True,
        timezone="Asia/Kolkata",
        public_base_url="https://demo.vaniai.in",
        database_url=f"sqlite:///{db_path}",
        redis_url="",
        celery_broker_url="",
        plivo_auth_id="test_auth",
        plivo_auth_token="test_token",
        plivo_default_from="+911232333434",
        deepgram_api_key="test_dg_key",
        groq_api_key="",  # triggers clean offline summary fallback
        groq_model="openai/gpt-oss-20b",
        groq_summary_model="openai/gpt-oss-20b",
        sarvam_api_key="",
        stt_model="nova-3",
        default_tts_voice="aura-2-thalia-en",
        voice_cost_per_min_inr=1.25,
        tenant_cache_ttl_seconds=300,
        whatsapp_access_token="",
        whatsapp_phone_number_id="",
        whatsapp_api_version="v21.0",
        whatsapp_default_template="appointment_confirmation",
        internal_api_token="secret-internal-token",
    )


def _next_monday() -> date:
    today = date.today() + timedelta(days=1)
    while today.weekday() != 0:
        today += timedelta(days=1)
    return today


def _next_sunday() -> date:
    today = date.today() + timedelta(days=1)
    while today.weekday() != 6:
        today += timedelta(days=1)
    return today


class VoiceEngineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_voice.db"
        self.settings = _make_settings(self.db_path)
        self.db = DatabaseManager(self.settings)
        self.cache = TenantCache(self.db, self.settings)
        asyncio.run(self._async_setup())

    def tearDown(self) -> None:
        asyncio.run(self._async_teardown())
        self.tmpdir.cleanup()

    async def _async_setup(self) -> None:
        await self.db.init()
        await self.cache.init()
        self.tenant_a = TenantConfig(
            id=str(uuid.uuid4()),
            business_name="CarePlus Dental Clinic",
            slug="careplus-dental",
            plivo_number="+918031008638",
            system_prompt="You are Priya at CarePlus Dental Clinic.",
            greeting_message="Namaste! Welcome to CarePlus Dental Clinic.",
            language_code="en-IN",
            keyterms=["CarePlus", "Ananthakrishnan", "Meenakshi"],
            tts_voice="aura-2-thalia-en",
            working_hours=dict(DEFAULT_WORKING_HOURS),
            slot_duration_mins=30,
            owner_whatsapp="+919876543210",
            monthly_minute_cap=500,
            minutes_used_current_cycle=10.0,
            is_active=True,
        )
        self.tenant_b = TenantConfig(
            id=str(uuid.uuid4()),
            business_name="Aura Salon",
            slug="aura-salon",
            plivo_number="+918031008639",
            system_prompt="You are Ananya at Aura Salon.",
            greeting_message="Hello! Welcome to Aura Salon.",
            language_code="en-IN",
            keyterms=["Indiranagar", "keratin"],
            tts_voice="aura-2-thalia-en",
            working_hours=dict(DEFAULT_WORKING_HOURS),
            slot_duration_mins=30,
            monthly_minute_cap=100,
            minutes_used_current_cycle=100.0,  # Over quota!
            is_active=True,
        )
        await self.db.upsert_tenant(self.tenant_a)
        await self.db.upsert_tenant(self.tenant_b)

    async def _async_teardown(self) -> None:
        await self.cache.close()
        await self.db.close()

    def test_slot_checking_booking_double_booking_and_tenant_isolation(self) -> None:
        async def run():
            mon = _next_monday().isoformat()
            sun = _next_sunday().isoformat()

            state_a = CallSessionState(
                tenant=self.tenant_a,
                caller_phone="+919900112233",
                plivo_call_uuid="call-uuid-1",
            )
            exec_a = AppointmentToolExecutor(self.db, state_a)

            # Sunday closed
            sun_res = await exec_a.check_available_slots(sun)
            self.assertTrue(sun_res["ok"])
            self.assertTrue(sun_res["closed"])
            self.assertEqual(sun_res["available_slots"], [])

            # Monday open
            mon_res = await exec_a.check_available_slots(mon)
            self.assertTrue(mon_res["ok"])
            self.assertIn("10:00", mon_res["available_slots"])

            # Book 10:00
            book1 = await exec_a.book_appointment(
                patient_name="Arjun Nair",
                date_str=mon,
                time_slot="10:00 AM",
                service_reason="Dental scaling",
            )
            self.assertTrue(book1["ok"])
            self.assertTrue(state_a.booking_created)

            # Double-book 10:00 for same tenant -> rejected
            book_dup = await exec_a.book_appointment(
                patient_name="Meera Menon",
                date_str=mon,
                time_slot="10:00",
                service_reason="Consultation",
            )
            self.assertFalse(book_dup["ok"])
            self.assertIn("taken", book_dup["error"].lower())

            # Tenant B can book 10:00 independently (strict tenant_id isolation)
            state_b = CallSessionState(
                tenant=self.tenant_b,
                caller_phone="+919900112233",
                plivo_call_uuid="call-uuid-2",
            )
            exec_b = AppointmentToolExecutor(self.db, state_b)
            book_b = await exec_b.book_appointment(
                patient_name="Rohan Verma",
                date_str=mon,
                time_slot="10:00",
                service_reason="Haircut",
            )
            self.assertTrue(book_b["ok"])

            # Tenant A cancels its booking -> slot becomes available again
            cancel_a = await exec_a.cancel_appointment(
                caller_phone="+919900112233",
                date_str=mon,
            )
            self.assertTrue(cancel_a["ok"])
            self.assertEqual(cancel_a["status"], "cancelled")

            mon_res_after = await exec_a.check_available_slots(mon)
            self.assertIn("10:00", mon_res_after["available_slots"])

            # Re-book 10:00 succeeds thanks to partial unique index
            rebook = await exec_a.book_appointment(
                patient_name="Lakshmi Iyer",
                date_str=mon,
                time_slot="10:00",
                service_reason="Root canal",
            )
            self.assertTrue(rebook["ok"])

        asyncio.run(run())

    def test_post_call_lifecycle_updates_minutes_and_persists_call_log(self) -> None:
        async def run():
            state = CallSessionState(
                tenant=self.tenant_a,
                caller_phone="+919900112233",
                plivo_call_uuid="plivo-uuid-999",
                booking_created=True,
                latest_booking={
                    "confirmation_id": "ABCD1234",
                    "patient_name": "Arjun Nair",
                    "date": _next_monday().isoformat(),
                    "time_slot": "10:30",
                    "service_reason": "Checkup",
                },
            )
            messages = [
                {"role": "system", "content": "Internal prompt"},
                {"role": "user", "content": "Hello, I want to book at 10:30 AM"},
                {"role": "assistant", "content": "Sure Arjun, I have booked 10:30 AM for you."},
            ]
            t0 = time.monotonic() - 90.0
            t1 = time.monotonic()
            call_log = await finalize_call(
                db=self.db,
                cache=self.cache,
                state=state,
                messages=messages,
                started_at_monotonic=t0,
                ended_at_monotonic=t1,
                settings=self.settings,
            )
            await asyncio.sleep(0.05)  # allow async enrichment task to settle

            self.assertEqual(call_log.duration_seconds, 90)
            self.assertTrue(call_log.booking_created)
            self.assertEqual(len(call_log.transcript), 2)

            updated_tenant = await self.db.get_tenant_by_id(self.tenant_a.id)
            assert updated_tenant is not None
            self.assertAlmostEqual(updated_tenant.minutes_used_current_cycle, 11.5, places=2)

        asyncio.run(run())

    def test_provider_factory_and_tool_registration(self) -> None:
        provider_settings = Settings(**{**self.settings.__dict__, "groq_api_key": "gsk_test_dummy"})
        factory = get_provider_factory(self.tenant_a, provider_settings)
        stt = factory.create_stt(self.tenant_a)
        tts = factory.create_tts(self.tenant_a)
        llm = factory.create_llm(self.tenant_a)
        state = CallSessionState(
            tenant=self.tenant_a,
            caller_phone="+919900112233",
            plivo_call_uuid="call-proto-1",
        )
        tools = register_tenant_tools(llm, self.db, state)
        self.assertEqual(len(tools.standard_tools), 3)
        self.assertIsNotNone(stt)
        self.assertIsNotNone(tts)

    def test_plivo_answer_webhook_routing_and_quota_gate(self) -> None:
        import voice_engine.main as ve_main

        # Wire test db & cache into FastAPI app globals
        ve_main.settings = self.settings
        ve_main.db = self.db
        ve_main.cache = self.cache

        with TestClient(ve_main.app) as client:
            # Ensure our test tenants exist on the app's initialized DB
            asyncio.run(self.db.upsert_tenant(self.tenant_a))
            asyncio.run(self.db.upsert_tenant(self.tenant_b))

            # 1. Active tenant within quota -> Stream XML
            resp = client.post(
                "/answer",
                data={
                    "To": "+918031008638",
                    "From": "+919876500001",
                    "CallUUID": "plivo-call-101",
                    "Direction": "inbound",
                },
                headers={"Host": "voice.vaniai.in", "X-Forwarded-Proto": "https"},
            )
            self.assertEqual(resp.status_code, 200)
            root = ET.fromstring(resp.text)
            stream = root.find("Stream")
            self.assertIsNotNone(stream)
            assert stream is not None
            self.assertEqual(stream.attrib["bidirectional"], "true")
            self.assertEqual(stream.attrib["contentType"], "audio/x-mulaw;rate=8000")
            stream_url = (stream.text or "").strip()
            self.assertTrue(stream_url.startswith("wss://voice.vaniai.in/ws?"))
            self.assertIn(f"tenant_id={self.tenant_a.id}", stream_url)
            self.assertIn("call_uuid=plivo-call-101", stream_url)

            # 2. Over-quota tenant -> Speak + Hangup
            resp_quota = client.post(
                "/answer",
                data={
                    "To": "+918031008639",
                    "From": "+919876500001",
                    "CallUUID": "plivo-call-102",
                    "Direction": "inbound",
                },
            )
            self.assertEqual(resp_quota.status_code, 200)
            root_q = ET.fromstring(resp_quota.text)
            self.assertIsNotNone(root_q.find("Speak"))
            self.assertIsNotNone(root_q.find("Hangup"))
            self.assertIsNone(root_q.find("Stream"))

            # 3. Unknown number -> Speak + Hangup
            resp_unknown = client.post(
                "/answer",
                data={"To": "+911122334455", "From": "+919876500001", "CallUUID": "plivo-call-103"},
            )
            self.assertEqual(resp_unknown.status_code, 200)
            root_u = ET.fromstring(resp_unknown.text)
            self.assertIsNotNone(root_u.find("Hangup"))


if __name__ == "__main__":
    unittest.main()
