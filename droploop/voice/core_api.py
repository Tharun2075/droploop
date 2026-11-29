"""One import point for the core API (droploop.core) used by the voice layer."""
from __future__ import annotations

from droploop.core import get_store, log, queue, tools, undo
from droploop.core.store import QUEUE, WRITES  # noqa: F401  (route lookups in app.py)
from droploop.core.tool_schemas import LIVE_DECLARATIONS as TOOL_SCHEMAS

USING_STUB = False  # kept for /healthz; the stub was removed when core merged

TOOL_NAMES = ("lookup_order", "mark_delivered", "post_cash", "book_reattempt", "cancel_order")
READ_TOOLS = ("lookup_order",)


def list_orders() -> list[dict]:
    """Order sheet rows, sorted by order id."""
    return sorted(get_store().list("orders").values(), key=lambda o: o["order_id"])


def call_tool(name: str, args: dict, actor: str, session_id: str) -> dict:
    if name not in TOOL_NAMES:
        return {"ok": False, "write_id": None, "queued_id": None, "reason": f"unknown tool {name}"}
    args = {k: v for k, v in (args or {}).items()}
    if "amount_inr" in args:
        args["amount_inr"] = int(round(float(args["amount_inr"])))
    try:
        if name in READ_TOOLS:
            return getattr(tools, name)(**args)
        return getattr(tools, name)(actor=actor, session_id=session_id, **args)
    except Exception as e:  # surface to the model, never crash the session
        return {"ok": False, "write_id": None, "queued_id": None, "reason": f"{type(e).__name__}: {e}"}
