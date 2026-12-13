"""Redis tenant configuration cache (<5ms lookup) with local in-memory fallback."""

from __future__ import annotations

import json
import time
from typing import Any

from loguru import logger

from voice_engine.config import Settings, get_settings
from voice_engine.db import DatabaseManager
from voice_engine.models import TenantConfig, normalize_phone

try:
    import redis.asyncio as aioredis
except ImportError:  # pragma: no cover - local venv fallback
    aioredis = None  # type: ignore[assignment]


class TenantCache:
    """Fast tenant config lookup keyed by E.164 Plivo number and tenant UUID."""

    def __init__(self, db: DatabaseManager, settings: Settings | None = None):
        self._db = db
        self._settings = settings or get_settings()
        self._ttl = self._settings.tenant_cache_ttl_seconds
        self._redis: Any = None
        self._local_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    @staticmethod
    def _phone_key(plivo_number: str) -> str:
        return f"tenant:phone:{normalize_phone(plivo_number)}"

    @staticmethod
    def _id_key(tenant_id: str) -> str:
        return f"tenant:id:{tenant_id}"

    async def init(self) -> None:
        if aioredis is None or not self._settings.redis_url:
            logger.info("Redis client unavailable; using in-memory TTL tenant cache")
            return
        try:
            client = aioredis.from_url(
                self._settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
            await client.ping()
            self._redis = client
            logger.info("Connected to Redis tenant cache")
        except Exception as exc:
            logger.warning(f"Redis unreachable ({exc}); falling back to in-memory tenant cache")
            self._redis = None

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    async def _get_raw(self, key: str) -> dict[str, Any] | None:
        if self._redis is not None:
            try:
                payload = await self._redis.get(key)
                if payload:
                    return json.loads(payload)
            except Exception as exc:
                logger.warning(f"Redis get failed for {key}: {exc}")

        entry = self._local_cache.get(key)
        if entry:
            expires_at, data = entry
            if time.monotonic() < expires_at:
                return data
            self._local_cache.pop(key, None)
        return None

    async def _set_raw(self, tenant: TenantConfig) -> None:
        payload_dict = tenant.to_cache_dict()
        phone_key = self._phone_key(tenant.plivo_number)
        id_key = self._id_key(tenant.id)
        expires_at = time.monotonic() + self._ttl
        self._local_cache[phone_key] = (expires_at, payload_dict)
        self._local_cache[id_key] = (expires_at, payload_dict)

        if self._redis is not None:
            try:
                serialized = json.dumps(payload_dict)
                pipe = self._redis.pipeline()
                pipe.setex(phone_key, self._ttl, serialized)
                pipe.setex(id_key, self._ttl, serialized)
                await pipe.execute()
            except Exception as exc:
                logger.warning(f"Redis setex failed: {exc}")

    async def get_by_phone(self, plivo_number: str) -> TenantConfig | None:
        normalized = normalize_phone(plivo_number)
        if not normalized:
            return None

        cached = await self._get_raw(self._phone_key(normalized))
        if cached is not None:
            return TenantConfig.from_dict(cached)

        tenant = await self._db.get_tenant_by_phone(normalized)
        if tenant is not None:
            await self._set_raw(tenant)
        return tenant

    async def get_by_id(self, tenant_id: str) -> TenantConfig | None:
        cached = await self._get_raw(self._id_key(tenant_id))
        if cached is not None:
            return TenantConfig.from_dict(cached)

        tenant = await self._db.get_tenant_by_id(tenant_id)
        if tenant is not None:
            await self._set_raw(tenant)
        return tenant

    async def invalidate(self, *, plivo_number: str = "", tenant_id: str = "") -> None:
        keys = []
        if plivo_number:
            keys.append(self._phone_key(plivo_number))
        if tenant_id:
            keys.append(self._id_key(tenant_id))

        for k in keys:
            self._local_cache.pop(k, None)

        if self._redis is not None and keys:
            try:
                await self._redis.delete(*keys)
            except Exception as exc:
                logger.warning(f"Redis delete failed for {keys}: {exc}")
