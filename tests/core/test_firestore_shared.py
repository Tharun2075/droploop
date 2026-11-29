"""Cross-instance store on the Firestore emulator.

Cloud Run and Agent Engine run in different processes, often on different
instances. With DROPLOOP_STORE=memory each has its own queue, so the verifier on
the next turn could read an empty one. These tests run two FirestoreBackend
clients (two "instances") against one emulator and check that a write queued by
one is seen by the other.

Needs `gcloud components install cloud-firestore-emulator` and Java; skipped
otherwise. FIRESTORE_EMULATOR_HOST already set = use that emulator.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

import pytest

pytest.importorskip("google.cloud.firestore")

from droploop.core import queue, store as store_mod, tools  # noqa: E402
from droploop.core.backend import FirestoreBackend  # noqa: E402
from droploop.core.seed import daysheet_path, seed  # noqa: E402
from droploop.core.store import Store  # noqa: E402

PROJECT = "droploop-test"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def emulator():
    host = os.environ.get("FIRESTORE_EMULATOR_HOST")
    proc = None
    if not host:
        if not shutil.which("gcloud") or not shutil.which("java"):
            pytest.skip("gcloud or java missing: no Firestore emulator")
        host = f"127.0.0.1:{_free_port()}"
        proc = subprocess.Popen(
            ["gcloud", "emulators", "firestore", "start", f"--host-port={host}", "--quiet"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://{host}/", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            os.killpg(proc.pid, 15)
            pytest.skip("Firestore emulator did not start (cloud-firestore-emulator installed?)")
    old = os.environ.get("FIRESTORE_EMULATOR_HOST")
    os.environ["FIRESTORE_EMULATOR_HOST"] = host
    yield host
    if old is None:
        os.environ.pop("FIRESTORE_EMULATOR_HOST", None)
    if proc is not None:
        os.killpg(proc.pid, 15)
        proc.wait(timeout=10)


@pytest.fixture
def two_instances(emulator):
    """A fresh database, seeded once; returns (cloud_run_store, agent_engine_store)."""
    urllib.request.urlopen(urllib.request.Request(
        f"http://{emulator}/emulator/v1/projects/{PROJECT}/databases/(default)/documents",
        method="DELETE"), timeout=10)
    a = Store(FirestoreBackend(project=PROJECT))
    b = Store(FirestoreBackend(project=PROJECT))
    seed(a)
    return a, b


def test_queued_item_visible_to_other_instance(two_instances):
    cloud_run, agent_engine = two_instances
    # O-101 expects Rs 1240 COD; Rs 500 is off by more than the Rs 100 limit.
    r = tools.post_cash("O-101", 500, actor="rider:R-07", session_id="s1", store=cloud_run)
    assert r["ok"] and r["queued_id"].startswith("Q-")
    pending = queue.list(store=agent_engine)
    assert [i["item_id"] for i in pending] == [r["queued_id"]]
    assert pending[0]["action"]["order_id"] == "O-101"


def test_approval_on_one_instance_writes_for_the_other(two_instances):
    cloud_run, agent_engine = two_instances
    qid = tools.post_cash("O-101", 500, "rider:R-07", "s1", store=agent_engine)["queued_id"]
    queue.approve(qid, "dispatcher:D-1", store=cloud_run)
    assert queue.list(store=agent_engine) == []
    assert agent_engine.get("orders/O-101")["cash_inr"] == 500


def test_parallel_writes_from_two_instances_get_unique_ids(two_instances):
    stores = two_instances
    out: list[dict] = []

    def rider(i: int):
        out.append(tools.mark_delivered(f"O-{101 + i}", "rider:R-07", f"s{i}",
                                        store=stores[i % 2]))

    threads = [threading.Thread(target=rider, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [r["write_id"] for r in out]
    assert all(r["ok"] for r in out) and len(set(ids)) == 6
    assert len(stores[1].writes()) == 6


def test_get_store_seeds_once_per_day_and_keeps_changes(emulator, monkeypatch, two_instances):
    monkeypatch.setenv("DROPLOOP_STORE", "firestore")
    monkeypatch.setenv("DROPLOOP_GCP_PROJECT", PROJECT)
    first, _ = two_instances
    first.backend.raw_delete(daysheet_path())  # a new day: no sheet yet
    monkeypatch.setattr(store_mod, "_STORE", None)
    monkeypatch.setattr(store_mod, "_SEEDED_DAY", None)
    s1 = store_mod.get_store()
    assert s1.get(daysheet_path())["status"] == "open"
    tools.mark_delivered("O-102", "rider:R-07", "s1", store=s1)
    # a second process starting the same day must not wipe the change
    monkeypatch.setattr(store_mod, "_STORE", None)
    monkeypatch.setattr(store_mod, "_SEEDED_DAY", None)
    s2 = store_mod.get_store()
    assert s2.get("orders/O-102")["status"] == "delivered"
