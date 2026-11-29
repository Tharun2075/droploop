"""Dispatcher fan-out: every connected console gets a fresh snapshot after any change."""
from __future__ import annotations

import time

from fastapi import WebSocket

from droploop.voice import core_api


def snapshot() -> dict:
    return {"type": "snapshot", "orders": core_api.list_orders(), "queue": core_api.queue.list(),
            "conflicts": core_api.undo.conflicts(), "log": core_api.log.recent(30), "stub": core_api.USING_STUB}


# /api/state is public; with the Firestore store every call reads whole collections,
# so a flood of calls would run past the free read quota. Serve one read per second.
STATE_TTL_S = 1.0
_cache: tuple[float, dict] | None = None


def cached_snapshot() -> dict:
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[0] >= STATE_TTL_S:
        _cache = (now, snapshot())
    return _cache[1]


def forget_snapshot() -> None:
    global _cache
    _cache = None


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def join(self, ws: WebSocket) -> None:
        self.clients.add(ws)
        await ws.send_json(snapshot())

    def leave(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def changed(self, event: dict | None = None) -> None:
        forget_snapshot()
        snap = snapshot()
        if event:
            snap["event"] = event
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(snap)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.leave(ws)


hub = Hub()
