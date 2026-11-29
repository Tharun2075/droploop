"""Risk check before any write. Risky actions go to the approval queue."""
from __future__ import annotations

import datetime as dt

CASH_TOLERANCE_INR = 100


def check(action: dict, store=None) -> dict:
    """action: {"tool", "order_id", "amount_inr"?, "slot"?} -> {"risk", "why"}."""
    from .store import get_store
    store = store or get_store()
    order = store.get(f"orders/{action.get('order_id')}")
    if order is None:
        return {"risk": "needs_approval", "why": f"unknown order {action.get('order_id')}"}
    tool = action.get("tool")
    if tool == "post_cash":
        amount, cod = int(action["amount_inr"]), int(order.get("cod_inr") or 0)
        if abs(amount - cod) > CASH_TOLERANCE_INR:
            return {"risk": "needs_approval",
                    "why": f"cash Rs {amount} differs from expected COD Rs {cod} "
                           f"by Rs {abs(amount - cod)} (limit Rs {CASH_TOLERANCE_INR})"}
    if tool == "book_reattempt":
        slot = dt.datetime.fromisoformat(action["slot"])
        sla = dt.datetime.fromisoformat(order["sla_end"])
        if slot > sla:
            return {"risk": "needs_approval",
                    "why": f"re-attempt slot {action['slot']} is past SLA end {order['sla_end']}"}
    if tool == "cancel_order" and (order.get("status") == "delivered"
                                   or order.get("cash_inr") is not None):
        return {"risk": "needs_approval",
                "why": f"order {order['order_id']} is already delivered or has cash recorded"}
    if tool == "post_cash":
        from .seed import daysheet_path
        ds = store.get(daysheet_path(order["rider_id"]))
        if ds is not None and ds.get("status") == "closed":
            return {"risk": "needs_approval", "why": "the rider's day sheet is already closed"}
    return {"risk": "ok", "why": ""}
