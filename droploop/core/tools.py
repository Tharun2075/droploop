"""Rider actions the voice agent can call. Each returns
{"ok", "write_id", "queued_id", "reason"}:

- written:  ok=True, write_id=<first write of the action>, queued_id=None
- queued:   ok=True, write_id=None, queued_id=<approval item>; nothing written yet
- refused:  ok=False, both None, reason says why (unknown order, wrong state, ...)

Every write runs inside one transaction and is a compare-and-set on the record
version read in that same transaction. Cash is only recorded, never moved.
"""
from __future__ import annotations

import datetime as dt
import re

from . import verifier
from .seed import daysheet_path
from .store import Ctx, Store, VersionConflict, get_store

OPEN = "out_for_delivery"


def _res(ok, write_id=None, queued_id=None, reason=""):
    return {"ok": ok, "write_id": write_id, "queued_id": queued_id, "reason": reason}


class Refused(Exception):
    pass


def _order(tx, order_id):
    doc = tx.get(f"orders/{order_id}")
    if doc is None:
        raise Refused(f"unknown order {order_id}")
    return doc


def _mark_delivered(store: Store, tx, a, ctx):
    path = f"orders/{a['order_id']}"
    o = _order(tx, a["order_id"])
    if o["status"] == "delivered":
        raise Refused(f"{a['order_id']} is already delivered")
    recs = store.set_fields(tx, path, {"status": "delivered"}, ctx, expect_version=o["version"])
    _maybe_close_day(store, tx, o["rider_id"], recs[0]["write_id"], ctx)
    return recs


def _maybe_close_day(store: Store, tx, rider_id, cause, ctx):
    """Two-hop dependency: last open order delivered -> close day sheet -> post cash total."""
    orders = [d for d in tx.list("orders").values() if d.get("rider_id") == rider_id]
    if any(d["status"] == OPEN for d in orders):
        return
    ds_path = daysheet_path(rider_id)
    ds = tx.get(ds_path)
    if ds is None or ds["status"] != "open":
        return
    close_ctx = Ctx(ctx.actor, ctx.session_id, caused_by=cause)
    close = store.set_fields(tx, ds_path, {"status": "closed"}, close_ctx,
                             expect_version=ds["version"])
    total = sum(int(d.get("cash_inr") or 0) for d in orders)
    total_ctx = Ctx(ctx.actor, ctx.session_id, caused_by=close[0]["write_id"])
    store.set_fields(tx, ds_path, {"cash_total_inr": total}, total_ctx,
                     expect_version=ds["version"] + 1)


def _post_cash(store: Store, tx, a, ctx):
    o = _order(tx, a["order_id"])
    return store.set_fields(tx, f"orders/{a['order_id']}", {"cash_inr": int(a["amount_inr"])},
                            ctx, expect_version=o["version"])


def _book_reattempt(store: Store, tx, a, ctx):
    o = _order(tx, a["order_id"])
    if o.get("reattempt_slot_id"):
        raise Refused(f"{a['order_id']} already has re-attempt slot {o['reattempt_slot_id']}")
    slot = dt.datetime.fromisoformat(a["slot"]).isoformat(timespec="minutes")
    for s in tx.list("slots").values():
        if s["rider_id"] == o["rider_id"] and s["slot"] == slot:
            raise Refused(f"slot {slot} is already booked for {s['order_id']}")
    slot_id, _ = Store.new_id(tx, "S")
    create = store.create(tx, f"slots/{slot_id}", {
        "slot_id": slot_id, "order_id": o["order_id"], "rider_id": o["rider_id"], "slot": slot,
    }, ctx)
    recs = store.set_fields(tx, f"orders/{o['order_id']}",
                            {"status": "reattempt_booked", "reattempt_slot_id": slot_id},
                            ctx, expect_version=o["version"])
    return recs + [create]


def _cancel_order(store: Store, tx, a, ctx):
    """Cancel deletes the order; its re-attempt slot goes with it (cascade, caused_by)."""
    o = _order(tx, a["order_id"])
    rec = store.delete(tx, f"orders/{o['order_id']}", ctx, expect_version=o["version"])
    if o.get("reattempt_slot_id"):
        spath = f"slots/{o['reattempt_slot_id']}"
        s = tx.get(spath)
        if s is not None:
            store.delete(tx, spath, Ctx(ctx.actor, ctx.session_id, caused_by=rec["write_id"]),
                         expect_version=s["version"])
    return [rec]


_ACTIONS = {
    "mark_delivered": _mark_delivered,
    "post_cash": _post_cash,
    "book_reattempt": _book_reattempt,
    "cancel_order": _cancel_order,
}


class _NeedsApproval(Exception):
    pass


def execute(action: dict, actor: str, session_id: str | None, store=None) -> dict:
    """Public write path: the verifier runs inside the write transaction, so risky actions
    are queued and a record that changed after a first check cannot slip past the gate."""
    return _execute(action, actor, session_id, store, verify=True)


def _execute_approved(action: dict, actor: str, session_id: str | None, store=None) -> dict:
    """Write without the verifier. Only queue.approve calls this, after a human decided."""
    return _execute(action, actor, session_id, store, verify=False)


def _execute(action: dict, actor: str, session_id: str | None, store, verify: bool) -> dict:
    store = store or get_store()
    fn = _ACTIONS[action["tool"]]
    ctx = Ctx(actor, session_id)

    def run(tx):
        if verify:
            risk = verifier.check(action, tx)
            if risk["risk"] == "needs_approval":
                raise _NeedsApproval(risk["why"])
        return fn(store, tx, action, ctx)

    try:
        recs = store.transact(run)
    except _NeedsApproval as e:
        from . import queue
        qid = queue.enqueue(action, str(e), actor, session_id, store)
        return _res(True, queued_id=qid, reason=f"needs dispatcher approval: {e}")
    except Refused as e:
        return _res(False, reason=str(e))
    except VersionConflict as e:
        return _res(False, reason=f"record changed, try again: {e}")
    if not recs:
        return _res(True, reason="no change (value already set)")
    return _res(True, write_id=recs[0]["write_id"], reason="written")


def resolve_order_id(value: str, store) -> str:
    """Accept a flat the model passed as order_id ("E22", "e 22", "E-22") and return its order id.
    The letter must match: a bare "22" is never guessed (E-22 vs L-22), it stays unknown."""
    if store.get(f"orders/{value}") is not None:
        return value
    key = re.sub(r"[\s\-_]", "", str(value)).upper()
    if key[:1].isalpha():
        for oid, o in store.list("orders").items():
            if re.sub(r"[\s\-_]", "", str(o.get("flat", ""))).upper() == key:
                return o.get("order_id", oid)
    return value


# Spoken ids: orders are "O-<n>", flats are a letter + digits (A-101, C-12). Digit words
# (English and Hindi) become digits; a bare number is never guessed, it gets candidates.
_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3",
                "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
                "shunya": "0", "ek": "1", "do": "2", "teen": "3", "char": "4", "chaar": "4",
                "paanch": "5", "panch": "5", "chhe": "6", "chhah": "6", "che": "6", "saat": "7",
                "aath": "8", "nau": "9"}


def _key(value) -> str:
    """'O-101' / 'o one oh one' / 'order O 101' -> 'O101'; '101' -> '101'; 'A-101' -> 'A101'."""
    letter, digits = "", ""
    for tok in re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split():
        m = re.fullmatch(r"([a-z])([\do]*\d[\do]*)", tok)  # "o1o1": a typed letter O for zero
        if m and not letter and not digits:
            letter, digits = m.group(1), m.group(2).replace("o", "0")
        elif tok.isdigit() or (letter and re.fullmatch(r"[\do]*\d[\do]*", tok)):
            digits += tok.replace("o", "0")
        elif len(tok) == 1 and tok.isalpha() and not letter and not digits:
            letter = tok
        elif tok in _DIGIT_WORDS and (digits or letter or tok not in ("o", "do")):
            digits += _DIGIT_WORDS[tok]
        # anything else (filler like "order", "ka", "wala") is skipped
    return letter.upper() + digits


def _row(o: dict) -> dict:
    return {"order_id": o["order_id"], "flat": o.get("flat"), "area": o.get("area"),
            "cod_inr": o.get("cod_inr"), "status": o.get("status"),
            "read_back": f"{o['order_id']} (flat {o.get('flat')})"}


def candidates(value, store=None, n: int = 3) -> list[dict]:
    """Closest orders to a spoken id: same digits first (order number or flat), then by spelling."""
    import difflib
    store = store or get_store()
    orders = [dict(o) for o in store.list("orders").values()]
    key = _key(value)
    digits = re.sub(r"\D", "", key)
    keys = {}
    for o in orders:
        keys.setdefault(_key(o["order_id"]), o)
        keys.setdefault(_key(o.get("flat", "")), o)
    hits = [o for o in orders if digits and digits in (re.sub(r"\D", "", o["order_id"]),
                                                       re.sub(r"\D", "", str(o.get("flat", ""))))]
    hits += [keys[k] for k in difflib.get_close_matches(key, list(keys), n=n * 2, cutoff=0.5)]
    out, seen = [], set()
    for o in hits:
        if o["order_id"] not in seen:
            seen.add(o["order_id"])
            out.append(_row(o))
    return out[:n]


def _ask(cands: list[dict]) -> str:
    if not cands:
        return "Ye order list mein nahi hai. Order number (O-...) ya flat dobara boliye."
    return "Kaunsa order? " + " ya ".join(c["read_back"] for c in cands) + "?"


def lookup_order(spoken: str, store=None) -> dict:
    """Read-only. Turn a spoken order id or flat into ONE order from today's list, or into
    candidates the agent must ask about. Never writes, never guesses a bare number."""
    store = store or get_store()
    if store.get(f"orders/{spoken}") is not None:
        return {"ok": True, "matched_by": "order_id", **_row(dict(store.get(f"orders/{spoken}")))}
    key = _key(spoken)
    if key[:1].isalpha():
        exact = {}
        for o in store.list("orders").values():
            o = dict(o)
            if _key(o["order_id"]) == key:
                exact[o["order_id"]] = (o, "order_id")
            elif _key(o.get("flat", "")) == key:
                exact.setdefault(o["order_id"], (o, "flat"))
        if len(exact) == 1:
            o, how = next(iter(exact.values()))
            return {"ok": True, "matched_by": f"spoken {how}", "heard": key, **_row(o)}
    cands = candidates(spoken, store)
    return {"ok": False, "heard": key, "reason": f"no exact order for {spoken!r}",
            "candidates": cands, "ask": _ask(cands)}


def _submit(action: dict, actor: str, session_id: str | None, store=None) -> dict:
    store = store or get_store()
    action = {**action, "order_id": resolve_order_id(action["order_id"], store)}
    order = store.get(f"orders/{action['order_id']}")
    if order is None:
        cands = candidates(action["order_id"], store)
        return {**_res(False, reason=f"unknown order {action['order_id']}"),
                "candidates": cands, "ask": _ask(cands)}
    risk = verifier.check(action, store)
    if risk["risk"] == "needs_approval":
        from . import queue
        qid = queue.enqueue(action, risk["why"], actor, session_id, store)
        out = _res(True, queued_id=qid, reason=f"needs dispatcher approval: {risk['why']}")
    else:
        out = execute(action, actor, session_id, store)
    # The confirmation speaks these, never the model's memory of what the rider said.
    return {**out, "order_id": action["order_id"], "flat": dict(order).get("flat")}


def mark_delivered(order_id: str, actor: str, session_id: str | None, store=None) -> dict:
    return _submit({"tool": "mark_delivered", "order_id": order_id}, actor, session_id, store)


def post_cash(order_id: str, amount_inr: int, actor: str, session_id: str | None,
              store=None) -> dict:
    try:
        amount = int(amount_inr)
    except (TypeError, ValueError):
        return _res(False, reason=f"amount must be whole rupees, got {amount_inr!r}")
    if amount < 0:
        return _res(False, reason="amount cannot be negative")
    store = store or get_store()
    out = _submit({"tool": "post_cash", "order_id": order_id, "amount_inr": amount},
                  actor, session_id, store)
    # Cash alone is not delivery: hand the model the follow-up instead of letting it infer one.
    order = store.get(f"orders/{out['order_id']}") if out.get("ok") else None
    if order is not None and dict(order).get("status") == OPEN:
        out["next_ask"] = f"{out['order_id']} delivered bhi hua?"
    return out


def book_reattempt(order_id: str, slot: str, actor: str, session_id: str | None,
                   store=None) -> dict:
    try:
        dt.datetime.fromisoformat(slot)
    except (TypeError, ValueError):
        return _res(False, reason=f"slot must be ISO local time like 2026-11-29T18:30, got {slot!r}")
    return _submit({"tool": "book_reattempt", "order_id": order_id, "slot": slot},
                   actor, session_id, store)


def cancel_order(order_id: str, actor: str, session_id: str | None, store=None) -> dict:
    return _submit({"tool": "cancel_order", "order_id": order_id}, actor, session_id, store)
