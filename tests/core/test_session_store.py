"""Per-session stores (DROPLOOP_STORE_PER_SESSION=1): parallel eval cases stay isolated."""
import asyncio
import contextvars

from droploop.core import get_store, store as store_mod, tools as core_tools


def test_session_stores_are_isolated(monkeypatch):
    monkeypatch.setenv("DROPLOOP_STORE_PER_SESSION", "1")

    async def case(sid: str, cancel: bool) -> bool:
        store_mod.use_session_store(sid)
        if cancel:
            core_tools.cancel_order("O-101", actor="rider:R-07", session_id=sid)
        await asyncio.sleep(0)
        return get_store().get("orders/O-101") is not None

    async def both():
        return await asyncio.gather(case("s-cancel", True), case("s-cash", False))

    cancelled, kept = asyncio.run(both())
    assert cancelled is False and kept is True
    # outside any session the shared store is untouched
    assert contextvars.copy_context().run(store_mod._SESSION_STORE.get) is None
