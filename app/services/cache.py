from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import redis.asyncio as redis

from app.core.config import settings

logger = logging.getLogger(__name__)


class Cache:
    """Redis-backed with an in-process fallback so local demos need no services."""

    def __init__(self) -> None:
        self._redis: redis.Redis | None = None
        self._local: dict[str, tuple[float, str]] = {}
        self._lock = asyncio.Lock()
        self.backend = "memory"

    async def connect(self) -> None:
        if not settings.redis_url:
            return
        try:
            client = redis.from_url(settings.redis_url, decode_responses=True)
            await asyncio.wait_for(client.ping(), timeout=2)
            self._redis = client
            self.backend = "redis"
            logger.info("redis cache connected")
        except Exception as exc:
            logger.warning("redis unavailable (%s); using in-memory cache", exc)

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    async def get(self, key: str) -> str | None:
        if self._redis is not None:
            try:
                return await self._redis.get(key)
            except Exception as exc:
                logger.warning("redis get failed: %s", exc)
        async with self._lock:
            item = self._local.get(key)
            if not item:
                return None
            expires_at, value = item
            if expires_at and expires_at < time.monotonic():
                self._local.pop(key, None)
                return None
            return value

    async def set(self, key: str, value: str, ttl_s: int | None = None) -> None:
        ttl = settings.cache_ttl_s if ttl_s is None else ttl_s
        if self._redis is not None:
            try:
                await self._redis.set(key, value, ex=ttl or None)
                return
            except Exception as exc:
                logger.warning("redis set failed: %s", exc)
        async with self._lock:
            self._local[key] = (time.monotonic() + ttl if ttl else 0.0, value)

    async def delete(self, key: str) -> None:
        if self._redis is not None:
            try:
                await self._redis.delete(key)
                return
            except Exception as exc:
                logger.warning("redis delete failed: %s", exc)
        async with self._lock:
            self._local.pop(key, None)

    async def delete_prefix(self, prefix: str) -> None:
        if self._redis is not None:
            try:
                async for key in self._redis.scan_iter(match=prefix + "*"):
                    await self._redis.delete(key)
                return
            except Exception as exc:
                logger.warning("redis prefix delete failed: %s", exc)
        async with self._lock:
            for key in [key for key in self._local if key.startswith(prefix)]:
                self._local.pop(key, None)

    async def get_json(self, key: str) -> Any | None:
        raw = await self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    async def set_json(self, key: str, value: Any, ttl_s: int | None = None) -> None:
        await self.set(key, json.dumps(value, ensure_ascii=False, default=str), ttl_s)

    async def health(self) -> bool:
        if self._redis is not None:
            try:
                await asyncio.wait_for(self._redis.ping(), timeout=1)
                return True
            except Exception:
                return False
        return False


cache = Cache()


class SessionStore:
    PREFIX = "session:"

    def __init__(self, store: Cache, ttl_s: int = 86400) -> None:
        self.store = store
        self.ttl_s = ttl_s

    def _key(self, session_id: str) -> str:
        return f"{self.PREFIX}{session_id}"

    async def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        data = await self.store.get_json(self._key(session_id))
        return data if isinstance(data, list) else []

    async def append_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        if not messages:
            return
        current = await self.get_messages(session_id)
        current.extend(messages)
        await self.store.set_json(self._key(session_id), current[-40:], self.ttl_s)

    async def clear(self, session_id: str) -> None:
        await self.store.delete(self._key(session_id))

    async def ttl(self, session_id: str) -> int | None:
        if self.store._redis is not None:
            try:
                return await self.store._redis.ttl(self._key(session_id))
            except Exception:
                return None
        return self.ttl_s


sessions = SessionStore(cache)
