"""Database repository with PostgreSQL (production) and SQLite (local dev) backends.

Maintains 100% schema and value-encoding compatibility with the Django ORM
in `dashboard/core/models.py` (including 32-char hex UUIDs on SQLite).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from loguru import logger

from voice_engine.config import Settings, get_settings
from voice_engine.models import (
    DEFAULT_WORKING_HOURS,
    AppointmentRecord,
    CallLogRecord,
    TenantConfig,
    canonical_uuid,
    normalize_phone,
    sqlite_uuid,
)


class SlotUnavailableError(Exception):
    """Raised when an appointment slot is already booked for a tenant."""


class DatabaseManager:
    """Tenant-isolated async repository backed by PostgreSQL or SQLite."""

    def __init__(self, settings: Settings | None = None):
        self._settings = settings or get_settings()
        self._is_sqlite = self._settings.is_sqlite
        self._sqlite_path = self._extract_sqlite_path(self._settings.database_url)
        self._pg_pool: Any = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _extract_sqlite_path(database_url: str) -> str:
        if database_url.startswith("sqlite:///"):
            return database_url[len("sqlite:///") :]
        if database_url.startswith("sqlite://"):
            return database_url[len("sqlite://") :]
        return "./ai_receptionist.db"

    @contextmanager
    def _connect_sqlite(self):
        db_path = Path(self._sqlite_path)
        if db_path.parent and str(db_path.parent) != ".":
            db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    async def init(self) -> None:
        """Initialize database connections and ensure tables/constraints exist."""
        if self._is_sqlite:
            await asyncio.to_thread(self._init_sqlite_sync)
            logger.info(f"Initialized SQLite database at {self._sqlite_path}")
            return

        # Production PostgreSQL backend (prefers psycopg / psycopg_pool, falls back to SQLAlchemy)
        try:
            from psycopg_pool import AsyncConnectionPool

            self._pg_pool = AsyncConnectionPool(
                conninfo=self._settings.database_url,
                min_size=2,
                max_size=15,
                open=False,
            )
            await self._pg_pool.open()
            await self._init_postgres_schema()
            logger.info("Initialized PostgreSQL connection pool (psycopg_pool)")
        except ImportError:
            import psycopg

            self._pg_pool = ("psycopg_direct", self._settings.database_url)
            await self._init_postgres_schema()
            logger.info("Initialized PostgreSQL direct connection mode (psycopg)")

    async def close(self) -> None:
        if self._pg_pool is not None and not isinstance(self._pg_pool, tuple):
            await self._pg_pool.close()
            self._pg_pool = None

    def _init_sqlite_sync(self) -> None:
        with self._connect_sqlite() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    id CHAR(32) PRIMARY KEY,
                    business_name VARCHAR(255) NOT NULL,
                    slug VARCHAR(120) NOT NULL UNIQUE,
                    plivo_number VARCHAR(32) NOT NULL UNIQUE,
                    system_prompt TEXT NOT NULL,
                    greeting_message TEXT NOT NULL DEFAULT '',
                    language_code VARCHAR(16) NOT NULL DEFAULT 'en-IN',
                    keyterms TEXT NOT NULL DEFAULT '[]',
                    tts_voice VARCHAR(128) NOT NULL DEFAULT 'aura-2-thalia-en',
                    working_hours TEXT NOT NULL DEFAULT '{}',
                    slot_duration_mins INTEGER NOT NULL DEFAULT 30,
                    owner_whatsapp VARCHAR(32) NOT NULL DEFAULT '',
                    monthly_minute_cap INTEGER NOT NULL DEFAULT 500,
                    minutes_used_current_cycle REAL NOT NULL DEFAULT 0.0,
                    consultation_fee_inr INTEGER NOT NULL DEFAULT 300,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tenants_plivo_number ON tenants(plivo_number);

                CREATE TABLE IF NOT EXISTS appointments (
                    id CHAR(32) PRIMARY KEY,
                    tenant_id CHAR(32) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
                    patient_name VARCHAR(255) NOT NULL,
                    caller_phone VARCHAR(32) NOT NULL,
                    appointment_date DATE NOT NULL,
                    time_slot TIME NOT NULL,
                    service_reason VARCHAR(255) NOT NULL DEFAULT 'General Consultation',
                    status VARCHAR(20) NOT NULL DEFAULT 'confirmed',
                    created_at DATETIME NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_appointments_tenant_date
                    ON appointments(tenant_id, appointment_date);
                CREATE INDEX IF NOT EXISTS idx_appointments_caller
                    ON appointments(tenant_id, caller_phone);
                CREATE UNIQUE INDEX IF NOT EXISTS uq_appointments_active_slot
                    ON appointments(tenant_id, appointment_date, time_slot)
                    WHERE status = 'confirmed';

                CREATE TABLE IF NOT EXISTS call_logs (
                    id CHAR(32) PRIMARY KEY,
                    tenant_id CHAR(32) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
                    plivo_call_uuid VARCHAR(128) NOT NULL UNIQUE,
                    caller_phone VARCHAR(32) NOT NULL,
                    direction VARCHAR(16) NOT NULL DEFAULT 'inbound',
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_inr DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
                    transcript TEXT NOT NULL DEFAULT '[]',
                    ai_summary TEXT NOT NULL DEFAULT '',
                    booking_created BOOLEAN NOT NULL DEFAULT 0,
                    created_at DATETIME NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_call_logs_tenant_created
                    ON call_logs(tenant_id, created_at);
                """
            )

    async def _init_postgres_schema(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS tenants (
            id UUID PRIMARY KEY,
            business_name VARCHAR(255) NOT NULL,
            slug VARCHAR(120) NOT NULL UNIQUE,
            plivo_number VARCHAR(32) NOT NULL UNIQUE,
            system_prompt TEXT NOT NULL,
            greeting_message TEXT NOT NULL DEFAULT '',
            language_code VARCHAR(16) NOT NULL DEFAULT 'en-IN',
            keyterms JSONB NOT NULL DEFAULT '[]'::jsonb,
            tts_voice VARCHAR(128) NOT NULL DEFAULT 'aura-2-thalia-en',
            working_hours JSONB NOT NULL DEFAULT '{}'::jsonb,
            slot_duration_mins INTEGER NOT NULL DEFAULT 30,
            owner_whatsapp VARCHAR(32) NOT NULL DEFAULT '',
            monthly_minute_cap INTEGER NOT NULL DEFAULT 500,
            minutes_used_current_cycle DOUBLE PRECISION NOT NULL DEFAULT 0.0,
            consultation_fee_inr INTEGER NOT NULL DEFAULT 300,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_tenants_plivo_number ON tenants(plivo_number);

        CREATE TABLE IF NOT EXISTS appointments (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            patient_name VARCHAR(255) NOT NULL,
            caller_phone VARCHAR(32) NOT NULL,
            appointment_date DATE NOT NULL,
            time_slot TIME NOT NULL,
            service_reason VARCHAR(255) NOT NULL DEFAULT 'General Consultation',
            status VARCHAR(20) NOT NULL DEFAULT 'confirmed',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_appointments_tenant_date
            ON appointments(tenant_id, appointment_date);
        CREATE UNIQUE INDEX IF NOT EXISTS uq_appointments_active_slot
            ON appointments(tenant_id, appointment_date, time_slot)
            WHERE status = 'confirmed';

        CREATE TABLE IF NOT EXISTS call_logs (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            plivo_call_uuid VARCHAR(128) NOT NULL UNIQUE,
            caller_phone VARCHAR(32) NOT NULL,
            direction VARCHAR(16) NOT NULL DEFAULT 'inbound',
            duration_seconds INTEGER NOT NULL DEFAULT 0,
            estimated_cost_inr NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
            transcript JSONB NOT NULL DEFAULT '[]'::jsonb,
            ai_summary TEXT NOT NULL DEFAULT '',
            booking_created BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_call_logs_tenant_created
            ON call_logs(tenant_id, created_at);
        """
        async with self._pg_connection() as conn:
            await conn.execute(ddl)

    class _PgConnCtx:
        def __init__(self, pool_or_tuple: Any):
            self._pool = pool_or_tuple
            self._conn = None
            self._ctx = None

        async def __aenter__(self):
            if isinstance(self._pool, tuple):
                import psycopg

                self._conn = await psycopg.AsyncConnection.connect(self._pool[1], autocommit=True)
                return self._conn
            self._ctx = self._pool.connection()
            self._conn = await self._ctx.__aenter__()
            return self._conn

        async def __aexit__(self, exc_type, exc, tb):
            if self._ctx is not None:
                await self._ctx.__aexit__(exc_type, exc, tb)
            elif self._conn is not None:
                await self._conn.close()

    def _pg_connection(self) -> "_PgConnCtx":
        return self._PgConnCtx(self._pg_pool)

    @staticmethod
    def _row_to_tenant(row: Any) -> TenantConfig:
        data = dict(row)
        if isinstance(data.get("keyterms"), str):
            data["keyterms"] = json.loads(data["keyterms"] or "[]")
        if isinstance(data.get("working_hours"), str):
            data["working_hours"] = json.loads(data["working_hours"] or "{}")
        return TenantConfig.from_dict(data)

    # ------------------------------------------------------------------
    # Tenant Queries
    # ------------------------------------------------------------------
    async def get_tenant_by_phone(self, plivo_number: str) -> TenantConfig | None:
        normalized = normalize_phone(plivo_number)
        if not normalized:
            return None

        if self._is_sqlite:
            return await asyncio.to_thread(self._get_tenant_by_phone_sqlite, normalized)

        async with self._pg_connection() as conn:
            from psycopg.rows import dict_row

            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "SELECT * FROM tenants WHERE plivo_number = %s LIMIT 1",
                    (normalized,),
                )
                row = await cur.fetchone()
                return self._row_to_tenant(row) if row else None

    def _get_tenant_by_phone_sqlite(self, normalized: str) -> TenantConfig | None:
        with self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM tenants WHERE plivo_number = ? LIMIT 1",
                (normalized,),
            ).fetchone()
            return self._row_to_tenant(row) if row else None

    async def get_tenant_by_id(self, tenant_id: str) -> TenantConfig | None:
        if self._is_sqlite:
            return await asyncio.to_thread(self._get_tenant_by_id_sqlite, sqlite_uuid(tenant_id))

        async with self._pg_connection() as conn:
            from psycopg.rows import dict_row

            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "SELECT * FROM tenants WHERE id = %s LIMIT 1",
                    (canonical_uuid(tenant_id),),
                )
                row = await cur.fetchone()
                return self._row_to_tenant(row) if row else None

    def _get_tenant_by_id_sqlite(self, tid_hex: str) -> TenantConfig | None:
        with self._connect_sqlite() as conn:
            row = conn.execute(
                "SELECT * FROM tenants WHERE id = ? LIMIT 1",
                (tid_hex,),
            ).fetchone()
            return self._row_to_tenant(row) if row else None

    async def upsert_tenant(self, tenant: TenantConfig) -> TenantConfig:
        now_utc = datetime.now(timezone.utc)
        if self._is_sqlite:
            await asyncio.to_thread(self._upsert_tenant_sqlite, tenant, now_utc)
            return tenant

        async with self._pg_connection() as conn:
            await conn.execute(
                """
                INSERT INTO tenants (
                    id, business_name, slug, plivo_number, system_prompt, greeting_message,
                    language_code, keyterms, tts_voice, working_hours, slot_duration_mins,
                    owner_whatsapp, monthly_minute_cap, minutes_used_current_cycle,
                    consultation_fee_inr, is_active, created_at, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s::jsonb, %s, %s::jsonb, %s,
                    %s, %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (plivo_number) DO UPDATE SET
                    business_name = EXCLUDED.business_name,
                    system_prompt = EXCLUDED.system_prompt,
                    greeting_message = EXCLUDED.greeting_message,
                    language_code = EXCLUDED.language_code,
                    keyterms = EXCLUDED.keyterms,
                    tts_voice = EXCLUDED.tts_voice,
                    working_hours = EXCLUDED.working_hours,
                    slot_duration_mins = EXCLUDED.slot_duration_mins,
                    owner_whatsapp = EXCLUDED.owner_whatsapp,
                    monthly_minute_cap = EXCLUDED.monthly_minute_cap,
                    consultation_fee_inr = EXCLUDED.consultation_fee_inr,
                    is_active = EXCLUDED.is_active,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    canonical_uuid(tenant.id),
                    tenant.business_name,
                    tenant.slug,
                    normalize_phone(tenant.plivo_number),
                    tenant.system_prompt,
                    tenant.greeting_message,
                    tenant.language_code,
                    json.dumps(tenant.keyterms),
                    tenant.tts_voice,
                    json.dumps(tenant.working_hours),
                    tenant.slot_duration_mins,
                    normalize_phone(tenant.owner_whatsapp),
                    tenant.monthly_minute_cap,
                    tenant.minutes_used_current_cycle,
                    tenant.consultation_fee_inr,
                    tenant.is_active,
                    now_utc,
                    now_utc,
                ),
            )
        return tenant

    def _upsert_tenant_sqlite(self, tenant: TenantConfig, now_utc: datetime) -> None:
        now_str = now_utc.strftime("%Y-%m-%d %H:%M:%S.%f")
        with self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO tenants (
                    id, business_name, slug, plivo_number, system_prompt, greeting_message,
                    language_code, keyterms, tts_voice, working_hours, slot_duration_mins,
                    owner_whatsapp, monthly_minute_cap, minutes_used_current_cycle,
                    consultation_fee_inr, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plivo_number) DO UPDATE SET
                    business_name = excluded.business_name,
                    system_prompt = excluded.system_prompt,
                    greeting_message = excluded.greeting_message,
                    language_code = excluded.language_code,
                    keyterms = excluded.keyterms,
                    tts_voice = excluded.tts_voice,
                    working_hours = excluded.working_hours,
                    slot_duration_mins = excluded.slot_duration_mins,
                    owner_whatsapp = excluded.owner_whatsapp,
                    monthly_minute_cap = excluded.monthly_minute_cap,
                    consultation_fee_inr = excluded.consultation_fee_inr,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at
                """,
                (
                    sqlite_uuid(tenant.id),
                    tenant.business_name,
                    tenant.slug,
                    normalize_phone(tenant.plivo_number),
                    tenant.system_prompt,
                    tenant.greeting_message,
                    tenant.language_code,
                    json.dumps(tenant.keyterms),
                    tenant.tts_voice,
                    json.dumps(tenant.working_hours),
                    tenant.slot_duration_mins,
                    normalize_phone(tenant.owner_whatsapp),
                    tenant.monthly_minute_cap,
                    tenant.minutes_used_current_cycle,
                    tenant.consultation_fee_inr,
                    1 if tenant.is_active else 0,
                    now_str,
                    now_str,
                ),
            )

    async def increment_tenant_minutes(self, tenant_id: str, delta_minutes: float) -> float:
        """Atomically add call minutes to `minutes_used_current_cycle`."""
        if delta_minutes <= 0:
            tenant = await self.get_tenant_by_id(tenant_id)
            return tenant.minutes_used_current_cycle if tenant else 0.0

        if self._is_sqlite:
            return await asyncio.to_thread(
                self._increment_tenant_minutes_sqlite, sqlite_uuid(tenant_id), delta_minutes
            )

        async with self._pg_connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE tenants
                    SET minutes_used_current_cycle = minutes_used_current_cycle + %s,
                        updated_at = NOW()
                    WHERE id = %s
                    RETURNING minutes_used_current_cycle
                    """,
                    (delta_minutes, canonical_uuid(tenant_id)),
                )
                row = await cur.fetchone()
                return float(row[0]) if row else 0.0

    def _increment_tenant_minutes_sqlite(self, tid_hex: str, delta_minutes: float) -> float:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        with self._connect_sqlite() as conn:
            conn.execute(
                """
                UPDATE tenants
                SET minutes_used_current_cycle = minutes_used_current_cycle + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (delta_minutes, now_str, tid_hex),
            )
            row = conn.execute(
                "SELECT minutes_used_current_cycle FROM tenants WHERE id = ?", (tid_hex,)
            ).fetchone()
            return float(row["minutes_used_current_cycle"]) if row else 0.0

    # ------------------------------------------------------------------
    # Appointment Queries (Strict tenant_id isolation on every query)
    # ------------------------------------------------------------------
    async def list_booked_slots(self, tenant_id: str, target_date: date) -> set[str]:
        """Return set of `HH:MM` strings currently confirmed for `tenant_id` on `target_date`."""
        if self._is_sqlite:
            return await asyncio.to_thread(
                self._list_booked_slots_sqlite, sqlite_uuid(tenant_id), target_date
            )

        async with self._pg_connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT time_slot
                    FROM appointments
                    WHERE tenant_id = %s AND appointment_date = %s AND status = 'confirmed'
                    """,
                    (canonical_uuid(tenant_id), target_date),
                )
                rows = await cur.fetchall()
                return {row[0].strftime("%H:%M") for row in rows}

    def _list_booked_slots_sqlite(self, tid_hex: str, target_date: date) -> set[str]:
        with self._connect_sqlite() as conn:
            rows = conn.execute(
                """
                SELECT time_slot
                FROM appointments
                WHERE tenant_id = ? AND appointment_date = ? AND status = 'confirmed'
                """,
                (tid_hex, target_date.isoformat()),
            ).fetchall()
            return {str(row["time_slot"])[:5] for row in rows}

    async def create_appointment(
        self,
        *,
        tenant_id: str,
        patient_name: str,
        caller_phone: str,
        appointment_date: date,
        time_slot: time,
        service_reason: str,
    ) -> AppointmentRecord:
        record = AppointmentRecord(
            id=str(uuid.uuid4()),
            tenant_id=canonical_uuid(tenant_id),
            patient_name=patient_name.strip(),
            caller_phone=normalize_phone(caller_phone),
            appointment_date=appointment_date,
            time_slot=time_slot,
            service_reason=service_reason.strip() or "General Consultation",
            status="confirmed",
        )

        if self._is_sqlite:
            await asyncio.to_thread(self._create_appointment_sqlite, record)
            return record

        try:
            async with self._pg_connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO appointments (
                        id, tenant_id, patient_name, caller_phone,
                        appointment_date, time_slot, service_reason, status, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        record.id,
                        record.tenant_id,
                        record.patient_name,
                        record.caller_phone,
                        record.appointment_date,
                        record.time_slot,
                        record.service_reason,
                        record.status,
                        record.created_at,
                    ),
                )
        except Exception as exc:
            if "uq_appointments_active_slot" in str(exc) or "unique" in str(exc).lower():
                raise SlotUnavailableError("Requested slot is already booked.") from exc
            raise
        return record

    def _create_appointment_sqlite(self, record: AppointmentRecord) -> None:
        try:
            with self._connect_sqlite() as conn:
                conn.execute(
                    """
                    INSERT INTO appointments (
                        id, tenant_id, patient_name, caller_phone,
                        appointment_date, time_slot, service_reason, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sqlite_uuid(record.id),
                        sqlite_uuid(record.tenant_id),
                        record.patient_name,
                        record.caller_phone,
                        record.appointment_date.isoformat(),
                        record.time_slot.strftime("%H:%M:%S"),
                        record.service_reason,
                        record.status,
                        record.created_at.strftime("%Y-%m-%d %H:%M:%S.%f"),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise SlotUnavailableError("Requested slot is already booked.") from exc

    async def cancel_appointment(
        self, *, tenant_id: str, caller_phone: str, appointment_date: date
    ) -> AppointmentRecord | None:
        normalized_phone = normalize_phone(caller_phone)
        if self._is_sqlite:
            return await asyncio.to_thread(
                self._cancel_appointment_sqlite,
                sqlite_uuid(tenant_id),
                normalized_phone,
                appointment_date,
            )

        async with self._pg_connection() as conn:
            from psycopg.rows import dict_row

            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    UPDATE appointments
                    SET status = 'cancelled'
                    WHERE id = (
                        SELECT id FROM appointments
                        WHERE tenant_id = %s
                          AND caller_phone = %s
                          AND appointment_date = %s
                          AND status = 'confirmed'
                        ORDER BY created_at DESC
                        LIMIT 1
                    )
                    RETURNING *
                    """,
                    (canonical_uuid(tenant_id), normalized_phone, appointment_date),
                )
                row = await cur.fetchone()
                if not row:
                    return None
                return AppointmentRecord(
                    id=canonical_uuid(row["id"]),
                    tenant_id=canonical_uuid(row["tenant_id"]),
                    patient_name=row["patient_name"],
                    caller_phone=row["caller_phone"],
                    appointment_date=row["appointment_date"],
                    time_slot=row["time_slot"],
                    service_reason=row["service_reason"],
                    status=row["status"],
                    created_at=row["created_at"],
                )

    def _cancel_appointment_sqlite(
        self, tid_hex: str, normalized_phone: str, appointment_date: date
    ) -> AppointmentRecord | None:
        with self._connect_sqlite() as conn:
            row = conn.execute(
                """
                SELECT * FROM appointments
                WHERE tenant_id = ?
                  AND caller_phone = ?
                  AND appointment_date = ?
                  AND status = 'confirmed'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (tid_hex, normalized_phone, appointment_date.isoformat()),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE appointments SET status = 'cancelled' WHERE id = ? AND tenant_id = ?",
                (row["id"], tid_hex),
            )
            return AppointmentRecord(
                id=canonical_uuid(row["id"]),
                tenant_id=canonical_uuid(row["tenant_id"]),
                patient_name=row["patient_name"],
                caller_phone=row["caller_phone"],
                appointment_date=date.fromisoformat(row["appointment_date"]),
                time_slot=time.fromisoformat(row["time_slot"]),
                service_reason=row["service_reason"],
                status="cancelled",
            )

    # ------------------------------------------------------------------
    # CallLog Queries
    # ------------------------------------------------------------------
    async def create_call_log(self, log: CallLogRecord) -> CallLogRecord:
        if self._is_sqlite:
            await asyncio.to_thread(self._create_call_log_sqlite, log)
            return log

        async with self._pg_connection() as conn:
            await conn.execute(
                """
                INSERT INTO call_logs (
                    id, tenant_id, plivo_call_uuid, caller_phone, direction,
                    duration_seconds, estimated_cost_inr, transcript, ai_summary,
                    booking_created, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                ON CONFLICT (plivo_call_uuid) DO UPDATE SET
                    duration_seconds = EXCLUDED.duration_seconds,
                    estimated_cost_inr = EXCLUDED.estimated_cost_inr,
                    transcript = EXCLUDED.transcript,
                    booking_created = EXCLUDED.booking_created
                """,
                (
                    canonical_uuid(log.id),
                    canonical_uuid(log.tenant_id),
                    log.plivo_call_uuid,
                    normalize_phone(log.caller_phone),
                    log.direction,
                    log.duration_seconds,
                    log.estimated_cost_inr,
                    json.dumps(log.transcript),
                    log.ai_summary,
                    log.booking_created,
                    log.created_at,
                ),
            )
        return log

    def _create_call_log_sqlite(self, log: CallLogRecord) -> None:
        with self._connect_sqlite() as conn:
            conn.execute(
                """
                INSERT INTO call_logs (
                    id, tenant_id, plivo_call_uuid, caller_phone, direction,
                    duration_seconds, estimated_cost_inr, transcript, ai_summary,
                    booking_created, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plivo_call_uuid) DO UPDATE SET
                    duration_seconds = excluded.duration_seconds,
                    estimated_cost_inr = excluded.estimated_cost_inr,
                    transcript = excluded.transcript,
                    booking_created = excluded.booking_created
                """,
                (
                    sqlite_uuid(log.id),
                    sqlite_uuid(log.tenant_id),
                    log.plivo_call_uuid,
                    normalize_phone(log.caller_phone),
                    log.direction,
                    log.duration_seconds,
                    float(log.estimated_cost_inr),
                    json.dumps(log.transcript),
                    log.ai_summary,
                    1 if log.booking_created else 0,
                    log.created_at.strftime("%Y-%m-%d %H:%M:%S.%f"),
                ),
            )

    async def update_call_summary(self, *, tenant_id: str, call_log_id: str, ai_summary: str) -> None:
        if self._is_sqlite:
            await asyncio.to_thread(
                self._update_call_summary_sqlite,
                sqlite_uuid(tenant_id),
                sqlite_uuid(call_log_id),
                ai_summary,
            )
            return

        async with self._pg_connection() as conn:
            await conn.execute(
                "UPDATE call_logs SET ai_summary = %s WHERE id = %s AND tenant_id = %s",
                (ai_summary, canonical_uuid(call_log_id), canonical_uuid(tenant_id)),
            )

    def _update_call_summary_sqlite(self, tid_hex: str, log_hex: str, ai_summary: str) -> None:
        with self._connect_sqlite() as conn:
            conn.execute(
                "UPDATE call_logs SET ai_summary = ? WHERE id = ? AND tenant_id = ?",
                (ai_summary, log_hex, tid_hex),
            )

    async def ensure_default_tenant(self) -> TenantConfig | None:
        """Seed a default CarePlus Dental Clinic tenant in dev if tenants table is empty."""
        plivo_num = normalize_phone(self._settings.plivo_default_from or "+918031008638")
        existing = await self.get_tenant_by_phone(plivo_num)
        if existing:
            return existing

        tenant = TenantConfig(
            id=str(uuid.uuid4()),
            business_name="CarePlus Dental Clinic",
            slug="careplus-dental-clinic",
            plivo_number=plivo_num,
            system_prompt=(
                "You are Priya, the friendly AI receptionist for CarePlus Dental Clinic in "
                "Thiruvananthapuram, Kerala. Consultation fee is 300 rupees. "
                "Help callers check available slots, book appointments, or cancel existing ones."
            ),
            greeting_message=(
                "Namaste! Thank you for calling CarePlus Dental Clinic. "
                "How may I help you today?"
            ),
            language_code="en-IN",
            keyterms=[
                "CarePlus",
                "Thiruvananthapuram",
                "Ananthakrishnan",
                "Meenakshi",
                "Suresh",
                "Lakshmi",
                "scaling",
                "root canal",
            ],
            tts_voice=self._settings.default_tts_voice,
            working_hours=dict(DEFAULT_WORKING_HOURS),
            slot_duration_mins=30,
            owner_whatsapp="",
            monthly_minute_cap=500,
            minutes_used_current_cycle=0.0,
            consultation_fee_inr=300,
            is_active=True,
        )
        return await self.upsert_tenant(tenant)
