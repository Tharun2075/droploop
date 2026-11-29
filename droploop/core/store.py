"""Versioned store: every write is a logged compare-and-set on the record version.

Record layout (business fields plus three bookkeeping keys):
  version  int            record version, +1 on every logged write
  _fv      {field: int}   field version: the record version of the write that
                          produced the field's current value
  _fw      {field: id}    write_id that produced the field's current value

A logged write appends one write record per changed field to the "writes"
collection (see CONTRACT.md). Extra keys beyond the contract, all additive:
  seq, txn_id, field_version_before, field_version_after, prev_write_id,
  undoes, undone_by.
"""
from __future__ import annotations

import contextvars
import os
import time
import uuid
from typing import Any

from .backend import Tx, make_backend

BOOK = ("version", "_fv", "_fw")
WRITES = "writes"
CONFLICTS = "conflicts"
QUEUE = "queue"
META_COUNTER = "meta/counter"
SYSTEM_COLLECTIONS = (WRITES, CONFLICTS, QUEUE, "meta")


class VersionConflict(Exception):
    """The record version moved between read and write."""


def business(doc: dict | None) -> dict | None:
    """Doc without bookkeeping keys."""
    if doc is None:
        return None
    return {k: v for k, v in doc.items() if k not in BOOK}


class Ctx:
    """Who is writing and why; one Ctx per logical write (one txn_id)."""

    def __init__(self, actor: str, session_id: str | None, caused_by: str | None = None,
                 undoes: str | None = None):
        self.actor = actor
        self.session_id = session_id
        self.caused_by = caused_by
        self.undoes = undoes
        self.txn_id = "T-" + uuid.uuid4().hex[:10]


class Store:
    def __init__(self, backend=None):
        self.backend = backend or make_backend()

    def transact(self, fn):
        return self.backend.transact(fn)

    # ---- ids -------------------------------------------------------------
    @staticmethod
    def next_seq(tx: Tx) -> int:
        meta = tx.get(META_COUNTER) or {"seq": 0}
        meta["seq"] += 1
        tx.set(META_COUNTER, meta)
        return meta["seq"]

    @staticmethod
    def new_id(tx: Tx, prefix: str) -> tuple[str, int]:
        seq = Store.next_seq(tx)
        return f"{prefix}-{seq:06d}", seq

    # ---- logged writes ---------------------------------------------------
    def _log(self, tx: Tx, ctx: Ctx, path: str, field: str, kind: str, before: Any, after: Any,
             vb: int, va: int, fvb: int | None, fva: int | None, prev: str | None,
             caused_by: str | None = None) -> dict:
        write_id, seq = self.new_id(tx, "W")
        rec = {
            "write_id": write_id, "seq": seq, "txn_id": ctx.txn_id,
            "record_path": path, "field": field, "kind": kind,
            "before": before, "after": after,
            "version_before": vb, "version_after": va,
            "field_version_before": fvb, "field_version_after": fva,
            "prev_write_id": prev,
            "actor": ctx.actor, "session_id": ctx.session_id, "ts": time.time(),
            "caused_by": ctx.caused_by if caused_by is None else caused_by,
            "undoes": ctx.undoes, "undone_by": None,
        }
        tx.set(f"{WRITES}/{write_id}", rec)
        return rec

    def set_fields(self, tx: Tx, path: str, changes: dict, ctx: Ctx,
                   expect_version: int | None = None,
                   restore: dict | None = None) -> list[dict]:
        """Compare-and-set one record: bump version once, log one record per field.

        expect_version: the version the caller read; mismatch raises VersionConflict.
        restore: {field: (field_version, write_id)} used by undo to put the field's
                 version/owner back to what it was before the undone write.
        """
        doc = tx.get(path)
        if doc is None:
            raise KeyError(path)
        v = doc.get("version", 0)
        if expect_version is not None and v != expect_version:
            raise VersionConflict(f"{path}: expected v{expect_version}, found v{v}")
        changes = {f: val for f, val in changes.items() if doc.get(f) != val or restore}
        if not changes:
            return []
        fv, fw = dict(doc.get("_fv", {})), dict(doc.get("_fw", {}))
        out = []
        for f, val in changes.items():
            new_fv, new_fw = v + 1, None
            if restore and f in restore:
                new_fv, prev_owner = restore[f]
            rec = self._log(tx, ctx, path, f, "set", doc.get(f), val, v, v + 1,
                            fv.get(f), new_fv, fw.get(f))
            new_fw = prev_owner if restore and f in restore else rec["write_id"]
            doc[f] = val
            fv[f], fw[f] = new_fv, new_fw
            out.append(rec)
        doc["version"], doc["_fv"], doc["_fw"] = v + 1, fv, fw
        tx.set(path, doc)
        return out

    def create(self, tx: Tx, path: str, data: dict, ctx: Ctx, version: int = 1,
               caused_by: str | None = None) -> dict:
        if tx.get(path) is not None:
            raise VersionConflict(f"{path}: already exists")
        data = business(data)
        rec = self._log(tx, ctx, path, "*", "create", None, data, 0, version, None, version, None,
                        caused_by)
        doc = dict(data)
        doc["version"] = version
        doc["_fv"] = {f: version for f in data}
        doc["_fw"] = {f: rec["write_id"] for f in data}
        tx.set(path, doc)
        return rec

    def delete(self, tx: Tx, path: str, ctx: Ctx, expect_version: int | None = None,
               caused_by: str | None = None) -> dict:
        doc = tx.get(path)
        if doc is None:
            raise KeyError(path)
        v = doc.get("version", 0)
        if expect_version is not None and v != expect_version:
            raise VersionConflict(f"{path}: expected v{expect_version}, found v{v}")
        rec = self._log(tx, ctx, path, "*", "delete", business(doc), None, v, v + 1, v, None,
                        None, caused_by)
        tx.delete(path)
        return rec

    # ---- reads -----------------------------------------------------------
    def get(self, path: str) -> dict | None:
        return self.transact(lambda tx: tx.get(path))

    def list(self, collection: str) -> dict[str, dict]:
        return self.transact(lambda tx: tx.list(collection))

    def writes(self) -> list[dict]:
        return sorted(self.list(WRITES).values(), key=lambda w: w["seq"])


_STORE: Store | None = None
_SEEDED_DAY: str | None = None
# Per-session stores (DROPLOOP_STORE_PER_SESSION=1, used by the ADK eval): every
# session gets its own freshly seeded memory store, so cases that run in parallel
# never see each other's writes (one case cancelling O-101 must not break another).
_SESSION_STORE: contextvars.ContextVar[Store | None] = contextvars.ContextVar(
    "droploop_session_store", default=None)
_SESSION_STORES: dict[str, Store] = {}


def per_session_enabled() -> bool:
    return os.environ.get("DROPLOOP_STORE_PER_SESSION") == "1"


def use_session_store(session_id: str) -> Store:
    """Bind a fresh seeded store for this session to the current context."""
    st = _SESSION_STORES.get(session_id)
    if st is None:
        from .backend import MemoryBackend
        from .seed import seed
        st = _SESSION_STORES[session_id] = Store(MemoryBackend())
        seed(st)
    _SESSION_STORE.set(st)
    return st


def get_store() -> Store:
    global _STORE, _SEEDED_DAY
    from .seed import day, daysheet_path, seed
    st = _SESSION_STORE.get()
    if st is not None:
        return st
    if _STORE is None:
        _STORE = Store()
    # A shared store (Firestore) outlives the process: seed once per day, so
    # every day starts with the demo orders O-101.. and an open day sheet.
    if _SEEDED_DAY != day():
        if _STORE.get("riders/R-07") is None or _STORE.get(daysheet_path()) is None:
            seed(_STORE)
        _SEEDED_DAY = day()
    return _STORE


def reset_store(backend=None, seed_data: bool = True) -> Store:
    """Fresh store (tests, demo reset). Memory backend unless one is given."""
    global _STORE, _SEEDED_DAY
    from .backend import MemoryBackend
    from .seed import day
    _STORE = Store(backend or MemoryBackend())
    _SEEDED_DAY = day()  # get_store() must not re-seed a store a test left empty
    if seed_data:
        from .seed import seed
        seed(_STORE)
    return _STORE
