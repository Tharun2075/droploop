"""Undo with compare-and-set. Never a blind restore.

undo(write_id) takes the whole logical write the id belongs to (all field
records sharing its txn_id) plus every write that was caused by it, directly or
through a chain (caused_by). It reverses them newest first. Each step first
proves the store still holds exactly what that write produced:

  set     field owner (_fw) is this write, field version (_fv) is the one it
          produced, the value equals its after-value, and the record version
          equals the last logged version (else someone edited outside the log)
  delete  the original id is still free (and, for a re-attempt slot, the slot
          time is not booked by another order)
  create  the record still sits at the version the create produced, unchanged

Fields of one logical write that pass are restored; those that fail, and every
older step after the first failure, go into ONE conflict item for a human.
Nothing is written for them.
"""
from __future__ import annotations

import time

from .store import CONFLICTS, WRITES, Ctx, Store, business, get_store


def _seq(w):
    return w["seq"]


def _check(tx, w, last_va) -> str | None:
    path, kind = w["record_path"], w["kind"]
    doc = tx.get(path)
    if kind == "set":
        if doc is None:
            return "record no longer exists"
        f = w["field"]
        owner = doc.get("_fw", {}).get(f)
        if owner != w["write_id"] or doc.get("_fv", {}).get(f) != w["field_version_after"]:
            return f"newer write {owner} on top of field {f}" if owner else \
                f"field {f} changed since this write"
        if doc.get(f) != w["after"]:
            return f"field {f} changed outside the log: expected {w['after']!r}, found {doc.get(f)!r}"
        if path in last_va and doc.get("version") != last_va[path]:
            return (f"record version v{doc.get('version')} does not match the log "
                    f"(v{last_va[path]}): edited outside the system")
        return None
    if kind == "delete":
        if doc is not None:
            return f"id {path} is taken again"
        before = w["before"] or {}
        if path.startswith("slots/"):
            for s in tx.list("slots").values():
                if s.get("rider_id") == before.get("rider_id") and s.get("slot") == before.get("slot"):
                    return f"slot {before.get('slot')} was rebooked by {s.get('order_id')}"
        return None
    if kind == "create":
        if doc is None:
            return "record no longer exists"
        if doc.get("version") != w["version_after"] or business(doc) != w["after"]:
            return "record changed since it was created"
        return None
    return f"unknown write kind {kind}"


def _apply(store: Store, tx, w, ctx) -> list[dict]:
    path, kind = w["record_path"], w["kind"]
    if kind == "set":
        doc = tx.get(path)
        return store.set_fields(tx, path, {w["field"]: w["before"]}, ctx,
                                expect_version=doc["version"],
                                restore={w["field"]: (w["field_version_before"], w["prev_write_id"])})
    if kind == "delete":
        return [store.create(tx, path, w["before"], ctx, version=w["version_after"] + 1)]
    doc = tx.get(path)
    return [store.delete(tx, path, ctx, expect_version=doc["version"])]


def _chain(writes: list[dict], w: dict) -> list[list[dict]]:
    """Logical write groups (by txn_id) of w and all its dependents, newest first."""
    by_txn: dict[str, list[dict]] = {}
    for x in writes:
        by_txn.setdefault(x["txn_id"], []).append(x)
    txns, ids = [w["txn_id"]], {x["write_id"] for x in by_txn[w["txn_id"]]}
    grew = True
    while grew:
        grew = False
        for x in writes:
            if x["caused_by"] in ids and x["txn_id"] not in txns:
                txns.append(x["txn_id"])
                ids |= {y["write_id"] for y in by_txn[x["txn_id"]]}
                grew = True
    groups = [sorted(by_txn[t], key=_seq, reverse=True) for t in txns]
    return sorted(groups, key=lambda g: g[0]["seq"], reverse=True)


class _Rollback(Exception):
    def __init__(self, bad):
        self.bad = bad


def _res(ok, undone, conflict_id, why, chain=()):
    return {"ok": ok, "undone": undone, "conflict_id": conflict_id, "why": why,
            "chain": list(chain)}


def undo(write_id: str, actor: str, session_id: str | None = None, store=None) -> dict:
    """-> {"ok", "undone": [write_ids reversed], "conflict_id", "why", "chain": [all ids]}

    All-or-nothing across the chain: if a step of an older write conflicts after newer
    writes were already reversed, that whole attempt is rolled back and only the conflict
    item is stored. The one partial case is inside the newest write (one logical write,
    one transaction): its passing fields are restored, its failing fields conflict (T6b)."""
    store = store or get_store()

    def fn(tx, rolled_back=None):
        w = tx.get(f"{WRITES}/{write_id}")
        if w is None:
            return _res(False, [], None, f"unknown write {write_id}")
        if w.get("undoes"):
            return _res(False, [], None, "this is an undo; redo is not supported")
        writes = sorted(tx.list(WRITES).values(), key=_seq)
        groups = _chain(writes, w)
        chain = [x["write_id"] for g in groups for x in g]
        todo = [[x for x in g if not x.get("undone_by")] for g in groups]
        todo = [g for g in todo if g]
        if not todo:
            return _res(False, [], None, "already undone", chain)
        last_va: dict[str, int] = {}
        for x in writes:
            last_va[x["record_path"]] = x["version_after"]
        undone, bad = [], []
        # recreating deleted records is all-or-nothing: every id in the chain must be free first
        blocked = [(x, why) for g in todo for x in g
                   if x["kind"] == "delete" and (why := _check(tx, x, last_va))]
        if blocked:
            ids = {x["write_id"] for x, _ in blocked}
            bad = blocked + [(x, "not undone: another record in the chain cannot be recreated")
                             for g in todo for x in g if x["write_id"] not in ids]
            todo = []
        if rolled_back is not None:
            failed = {x["write_id"] for x, _ in rolled_back}
            bad = [(x, "not undone: an older step in the chain conflicted")
                   for g in todo for x in g if x["write_id"] not in failed] + rolled_back
            bad.sort(key=lambda b: -b[0]["seq"])
            todo = []
        for i, group in enumerate(todo):
            for x in group:
                why = _check(tx, x, last_va)
                if why:
                    bad.append((x, why))
                    continue
                ctx = Ctx(actor, session_id, undoes=x["write_id"])
                for rec in _apply(store, tx, x, ctx):
                    last_va[rec["record_path"]] = rec["version_after"]
                    x["undone_by"] = rec["write_id"]
                tx.set(f"{WRITES}/{x['write_id']}", x)
                undone.append(x["write_id"])
            if bad:
                for rest in todo[i + 1:]:
                    bad += [(x, "not undone: a newer step in the chain conflicted") for x in rest]
                if i > 0 and undone and rolled_back is None:
                    raise _Rollback(bad)  # newer steps were written: abort, keep the sheet whole
                break
        if not bad:
            group_ids = {x["write_id"] for x in groups[-1]} | {write_id}
            for c in tx.list(CONFLICTS).values():
                if c["status"] == "open" and c["write_id"] in group_ids:
                    c.update(status="resolved", resolved_by=actor, resolved_ts=time.time())
                    tx.set(f"{CONFLICTS}/{c['conflict_id']}", c)
            return _res(True, undone, None, "undone", chain)
        cid, _ = Store.new_id(tx, "C")
        tx.set(f"{CONFLICTS}/{cid}", {
            "conflict_id": cid, "write_id": write_id, "status": "open",
            "requested_by": actor, "session_id": session_id, "ts": time.time(),
            "undone": undone,
            "items": [{"write_id": x["write_id"], "record_path": x["record_path"],
                       "field": x["field"], "kind": x["kind"], "undo_would_write": x["before"],
                       "why": why} for x, why in bad],
        })
        fields = ", ".join(sorted({x["field"] for x, _ in bad}))
        return _res(False, undone, cid, f"conflict on {fields}: needs a human", chain)

    try:
        return store.transact(fn)
    except _Rollback as r:
        # redo without writing the chain: every step is reported, none is undone
        return store.transact(lambda tx: fn(tx, rolled_back=r.bad))


def conflicts(status: str | None = "open", store=None) -> list[dict]:
    items = (store or get_store()).list(CONFLICTS).values()
    return sorted((c for c in items if status is None or c["status"] == status),
                  key=lambda c: c["conflict_id"])
