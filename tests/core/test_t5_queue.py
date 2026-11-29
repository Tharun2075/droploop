"""T5: cash mismatch > Rs 100 and re-attempt past SLA, 10 cases each.
Pass: 20/20 land in the queue un-written; approve writes, reject leaves the record unchanged."""
import datetime as dt

import pytest

from droploop.core import queue, tools
from droploop.core.seed import order_ids
from tests.core.conftest import biz, diff

COD_ORDERS = ["O-101", "O-103", "O-104", "O-106", "O-107", "O-108", "O-110", "O-111", "O-112",
              "O-101"]
CASH_DELTAS = [101, -101, 250, -500, 1000, 101, -320, 2000, 150, -1240]


def cash_cases():
    return [("post_cash", oid, d) for oid, d in zip(COD_ORDERS, CASH_DELTAS)]


def slot_cases():
    # minutes past each order's SLA end
    return [("book_reattempt", oid, m) for oid, m in zip(order_ids()[:10],
                                                          [1, 5, 30, 60, 90, 120, 240, 600, 1440, 2880])]


CASES = cash_cases() + slot_cases()


def submit(store, tool, oid, k):
    order = store.get(f"orders/{oid}")
    if tool == "post_cash":
        amount = order["cod_inr"] + k
        return tools.post_cash(oid, amount, "R-07", "s-t5"), ("cash_inr", amount)
    slot = (dt.datetime.fromisoformat(order["sla_end"]) + dt.timedelta(minutes=k)).isoformat(
        timespec="minutes")
    return tools.book_reattempt(oid, slot, "R-07", "s-t5"), ("status", "reattempt_booked")


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("tool,oid,k", CASES)
def test_t5_queued_unwritten_then_decided(store, tool, oid, k, decision):
    before = biz(store)
    res, (field, value) = submit(store, tool, oid, k)
    assert res["ok"] and res["write_id"] is None and res["queued_id"], res
    assert diff(before, biz(store)) == [], "queued action was written"
    assert [i["item_id"] for i in queue.list()] == [res["queued_id"]]
    assert store.writes() == []

    if decision == "reject":
        out = queue.reject(res["queued_id"], "dispatcher-1")
        assert out["ok"] and out["write_id"] is None
        assert diff(before, biz(store)) == []
        assert store.writes() == []
        assert queue.list("rejected")[0]["decided_by"] == "dispatcher-1"
    else:
        out = queue.approve(res["queued_id"], "dispatcher-1")
        assert out["ok"] and out["write_id"], out
        assert store.get(f"orders/{oid}")[field] == value
        assert queue.list("approved")[0]["write_id"] == out["write_id"]
    # a decided item cannot be decided again
    assert not queue.approve(res["queued_id"], "dispatcher-2")["ok"]
    assert not queue.reject(res["queued_id"], "dispatcher-2")["ok"]


def test_t5_case_count():
    assert len(cash_cases()) == 10 and len(slot_cases()) == 10


@pytest.mark.parametrize("delta", [0, 100, -100, 37])
def test_cash_within_tolerance_writes_directly(store, delta):
    cod = store.get("orders/O-104")["cod_inr"]
    res = tools.post_cash("O-104", cod + delta, "R-07", "s")
    assert res["write_id"] and res["queued_id"] is None
    assert store.get("orders/O-104")["cash_inr"] == cod + delta


def test_reattempt_within_sla_writes_directly(store):
    sla = store.get("orders/O-105")["sla_end"]
    res = tools.book_reattempt("O-105", sla, "R-07", "s")
    assert res["write_id"] and queue.list() == []


def test_cancel_after_delivery_needs_approval(store):
    tools.mark_delivered("O-102", "R-07", "s")
    res = tools.cancel_order("O-102", "R-07", "s")
    assert res["queued_id"] and store.get("orders/O-102") is not None


def test_bad_inputs_refused(store):
    assert not tools.post_cash("O-999", 10, "R-07", "s")["ok"]
    assert not tools.post_cash("O-101", "twelve", "R-07", "s")["ok"]
    assert not tools.post_cash("O-101", -5, "R-07", "s")["ok"]
    assert not tools.book_reattempt("O-101", "tomorrow evening", "R-07", "s")["ok"]
    assert store.writes() == [] and queue.list() == []


def test_verifier_runs_inside_write_transaction(store, monkeypatch):
    """A delivery that lands between the first check and the write still sends cancel to the queue."""
    from droploop.core import verifier
    real = verifier.check
    calls = []

    def racy(action, s=None):
        if not calls:
            calls.append(1)
            out = real(action, s)
            tools.execute({"tool": "mark_delivered", "order_id": "O-102"}, "R-07", "s2")
            return out
        return real(action, s)

    monkeypatch.setattr(verifier, "check", racy)
    res = tools.cancel_order("O-102", "R-07", "s")
    assert res["queued_id"] and store.get("orders/O-102")["status"] == "delivered"


def test_f1_public_execute_cannot_bypass_approval(store):
    before = biz(store)
    res = tools.execute({"tool": "post_cash", "order_id": "O-104", "amount_inr": 99999},
                        "voice", "s")
    assert res["queued_id"] and res["reason"].startswith("needs dispatcher approval")
    assert diff(before, biz(store)) == []


def test_f5_failed_execute_does_not_strand_queue_item(store, monkeypatch):
    qid = tools.execute({"tool": "post_cash", "order_id": "O-104", "amount_inr": 99999},
                        "voice", "s")["queued_id"]

    def boom(*a, **k):
        raise RuntimeError("store down")
    monkeypatch.setattr(tools, "_execute_approved", boom)
    res = queue.approve(qid, "dispatcher-1")
    assert not res["ok"]
    item = [i for i in queue.list(None) if i["item_id"] == qid][0]
    assert item["status"] == "failed" and "store down" in item["result"]


def test_flat_with_letter_resolves_and_bare_number_does_not(store):
    from droploop.core import tools
    for spoken in ("L22", "l 22", "L-22"):
        assert tools.resolve_order_id(spoken, store) == "O-111", spoken
    assert tools.resolve_order_id("22", store) == "22"  # letter lost: never guess
    assert tools.resolve_order_id("E22", store) == "E22"  # E-22 not on the sheet
    r = tools.mark_delivered("E22", "rider:R-07", "s1", store)
    assert not r["ok"] and "unknown order" in r["reason"]
    r = tools.mark_delivered("L22", "rider:R-07", "s1", store)
    assert r["ok"] and store.get("orders/O-111")["status"] == "delivered"
