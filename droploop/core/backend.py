"""Document backends for the DropLoop store.

A backend holds JSON-safe documents addressed by "collection/doc_id" paths and
runs a function inside a transaction. Two backends share one interface:

- MemoryBackend: in-process dict guarded by a lock (tests, local demo).
- FirestoreBackend: google-cloud-firestore with real transactions
  (DROPLOOP_STORE=firestore).

Writes inside a transaction are buffered by Tx and committed together at the end,
so the Firestore rule "all reads before any write" always holds, and reads see the
transaction's own pending writes.
"""
from __future__ import annotations

import copy
import os
import threading
from typing import Any, Callable

_DELETED = object()
MAX_TX_ATTEMPTS = 30


class Tx:
    """One transaction: read-your-writes buffer over a backend reader."""

    def __init__(self, reader: Callable[[str], dict | None],
                 lister: Callable[[str], dict[str, dict]]):
        self._reader = reader
        self._lister = lister
        self.pending: dict[str, Any] = {}

    def get(self, path: str) -> dict | None:
        if path in self.pending:
            doc = self.pending[path]
            return None if doc is _DELETED else copy.deepcopy(doc)
        return self._reader(path)

    def list(self, collection: str) -> dict[str, dict]:
        docs = self._lister(collection)
        prefix = collection + "/"
        for path, doc in self.pending.items():
            if path.startswith(prefix):
                if doc is _DELETED:
                    docs.pop(path, None)
                else:
                    docs[path] = copy.deepcopy(doc)
        return docs

    def set(self, path: str, doc: dict) -> None:
        self.pending[path] = copy.deepcopy(doc)

    def delete(self, path: str) -> None:
        self.pending[path] = _DELETED


class MemoryBackend:
    name = "memory"

    def __init__(self) -> None:
        self._docs: dict[str, dict] = {}
        self._lock = threading.RLock()

    def _read(self, path: str) -> dict | None:
        doc = self._docs.get(path)
        return copy.deepcopy(doc) if doc is not None else None

    def _list(self, collection: str) -> dict[str, dict]:
        prefix = collection + "/"
        return {p: copy.deepcopy(d) for p, d in self._docs.items() if p.startswith(prefix)}

    def transact(self, fn: Callable[[Tx], Any]) -> Any:
        with self._lock:
            tx = Tx(self._read, self._list)
            result = fn(tx)
            for path, doc in tx.pending.items():
                if doc is _DELETED:
                    self._docs.pop(path, None)
                else:
                    self._docs[path] = doc
            return result

    # Direct access outside the log (seed data, and tests that simulate an edit
    # made straight in the Firestore console).
    def raw_get(self, path: str) -> dict | None:
        with self._lock:
            return self._read(path)

    def raw_put(self, path: str, doc: dict) -> None:
        with self._lock:
            self._docs[path] = copy.deepcopy(doc)

    def raw_delete(self, path: str) -> None:
        with self._lock:
            self._docs.pop(path, None)

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return copy.deepcopy(self._docs)


class FirestoreBackend:
    """Firestore backend. Paths map 1:1 to Firestore documents."""

    name = "firestore"

    def __init__(self, project: str | None = None, database: str | None = None):
        from google.cloud import firestore  # lazy: optional dependency

        self._fs = firestore
        self._client = firestore.Client(
            project=project or os.environ.get("DROPLOOP_GCP_PROJECT"),  # None = project from Application Default Credentials
            database=database or os.environ.get("DROPLOOP_FIRESTORE_DB", "(default)"),
        )

    def transact(self, fn: Callable[[Tx], Any]) -> Any:
        client = self._client

        @self._fs.transactional
        def run(transaction):
            def reader(path: str) -> dict | None:
                snap = client.document(path).get(transaction=transaction)
                return snap.to_dict() if snap.exists else None

            def lister(collection: str) -> dict[str, dict]:
                return {f"{collection}/{s.id}": s.to_dict()
                        for s in client.collection(collection).stream(transaction=transaction)}

            tx = Tx(reader, lister)
            result = fn(tx)
            for path, doc in tx.pending.items():
                ref = client.document(path)
                if doc is _DELETED:
                    transaction.delete(ref)
                else:
                    transaction.set(ref, doc)
            return result

        # Every write bumps one sequence doc, so parallel writers contend on it;
        # the SDK default of 5 attempts fails at ~6 parallel writes (emulator test).
        return run(client.transaction(max_attempts=MAX_TX_ATTEMPTS))

    def raw_get(self, path: str) -> dict | None:
        snap = self._client.document(path).get()
        return snap.to_dict() if snap.exists else None

    def raw_put(self, path: str, doc: dict) -> None:
        self._client.document(path).set(doc)

    def raw_delete(self, path: str) -> None:
        self._client.document(path).delete()

    def snapshot(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for coll in self._client.collections():
            for s in coll.stream():
                out[f"{coll.id}/{s.id}"] = s.to_dict()
        return out


def make_backend(kind: str | None = None):
    kind = (kind or os.environ.get("DROPLOOP_STORE", "memory")).lower()
    if kind == "firestore":
        return FirestoreBackend()
    if kind == "memory":
        return MemoryBackend()
    raise ValueError(f"unknown DROPLOOP_STORE={kind!r} (use memory or firestore)")
