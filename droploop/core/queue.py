"""Approval queue: risky actions wait here, un-written, until a human decides."""
from __future__ import annotations

import time

from .store import QUEUE, Store, get_store


def enqueue(action: dict, why: str, actor: str, session_id: str | None, store=None) -> str:
    store = store or get_store()

    def fn(tx):
        item_id, _ = Store.new_id(tx, "Q")
        tx.set(f"{QUEUE}/{item_id}", {
            "item_id": item_id, "action": action, "why": why, "status": "pending",
            "requested_by": actor, "session_id": session_id, "ts": time.time(),
            "decided_by": None, "write_id": None,
        })
        return item_id
    return store.transact(fn)


def list(status: str | None = "pending", store=None) -> "list[dict]":  # noqa: A001
    items = (store or get_store()).list(QUEUE).values()
    return sorted((i for i in items if status is None or i["status"] == status),
                  key=lambda i: i["item_id"])


def _decide(item_id: str, approver: str, status: str, store) -> dict | None:
    def fn(tx):
        item = tx.get(f"{QUEUE}/{item_id}")
        if item is None or item["status"] != "pending":
            return None
        item.update(status=status, decided_by=approver, decided_ts=time.time())
        tx.set(f"{QUEUE}/{item_id}", item)
        return item
    return store.transact(fn)


def approve(item_id: str, approver: str, store=None) -> dict:
    from . import tools
    store = store or get_store()
    item = _decide(item_id, approver, "approving", store)
    if item is None:
        return {"ok": False, "write_id": None, "queued_id": item_id, "reason": "not pending"}
    try:
        res = tools._execute_approved(item["action"], approver, item["session_id"], store=store)
    except Exception as e:  # never leave an item stuck in "approving"
        res = {"ok": False, "write_id": None, "reason": f"error: {e}"}

    def fn(tx):
        it = tx.get(f"{QUEUE}/{item_id}")
        it.update(status="approved" if res["ok"] else "failed", write_id=res["write_id"],
                  result=res["reason"])
        tx.set(f"{QUEUE}/{item_id}", it)
    store.transact(fn)
    return dict(res, queued_id=item_id)


def reject(item_id: str, approver: str, store=None) -> dict:
    item = _decide(item_id, approver, "rejected", store or get_store())
    if item is None:
        return {"ok": False, "write_id": None, "queued_id": item_id, "reason": "not pending"}
    return {"ok": True, "write_id": None, "queued_id": item_id, "reason": "rejected, nothing written"}
