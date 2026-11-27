from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RunChannel:
    buffer: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=1500))
    subscribers: set[asyncio.Queue] = field(default_factory=set)
    seq: int = 0
    closed: bool = False


class EventBus:
    def __init__(self) -> None:
        self._channels: dict[str, RunChannel] = {}
        self._lock = asyncio.Lock()

    async def _channel(self, run_id: str) -> RunChannel:
        channel = self._channels.get(run_id)
        if channel is None:
            async with self._lock:
                channel = self._channels.setdefault(run_id, RunChannel())
        return channel

    async def publish(self, run_id: str, event_type: str, data: dict[str, Any] | None = None) -> None:
        channel = await self._channel(run_id)
        channel.seq += 1
        event = {
            "seq": channel.seq,
            "type": event_type,
            "run_id": run_id,
            "ts": time.time(),
            "data": data or {},
        }
        channel.buffer.append(event)
        for queue in list(channel.subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(event)
                except Exception:
                    pass

    async def close(self, run_id: str) -> None:
        channel = await self._channel(run_id)
        if channel.closed:
            return
        channel.closed = True
        for queue in list(channel.subscribers):
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    async def subscribe(self, run_id: str) -> AsyncIterator[dict[str, Any]]:
        channel = await self._channel(run_id)
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        replay = list(channel.buffer)
        channel.subscribers.add(queue)
        try:
            for event in replay:
                yield event
            if channel.closed:
                return
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item
        finally:
            channel.subscribers.discard(queue)

    async def clear(self, run_id: str) -> None:
        self._channels.pop(run_id, None)

    def channel_count(self) -> int:
        return len(self._channels)


event_bus = EventBus()
