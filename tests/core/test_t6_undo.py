"""T6a-f: dependency-aware undo. Each case runs 3 times; every run ends with a snapshot diff
of the whole store against the hand-computed expected state (zero silent overwrites)."""
import pytest

from droploop.core import tools, undo
from droploop.core.seed import daysheet_path, order_ids
from droploop.core.store import Ctx
from tests.core.conftest import biz

RUNS = [1, 2, 3]
O = "orders/O-104"


def setf(store, path, changes, actor, session):
    recs = store.transact(lambda tx: store.set_fields(tx, path, changes, Ctx(actor, session)))
    return recs[0]["write_id"]


@pytest.mark.parametrize("run", RUNS)
def test_t6a_undo_restores_only_its_field(store, snap_report, run):
    base = biz(store)
    bad = setf(store, O, {"status": "delivered"}, "R-07", "s-bad")       # v2
    setf(store, O, {"note": "gate locked, call guard"}, "dispatcher-1", "s-d")  # v3
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert res["ok"] and res["undone"] == [bad], res
    exp = {**base, O: {**base[O], "note": "gate locked, call guard"}}
    assert snap_report(exp, biz(store)) == []
    assert store.get(O)["version"] == 4


@pytest.mark.parametrize("run", RUNS)
def test_t6b_partial_undo_raises_conflict_for_cash(store, snap_report, run):
    base = biz(store)
    bad = setf(store, O, {"cash_inr": 3210, "status": "delivered"}, "R-07", "s-bad")
    setf(store, O, {"cash_inr": 2310}, "dispatcher-1", "s-d")
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"]
    assert len(res["undone"]) == 1
    c = undo.conflicts()
    assert len(c) == 1 and [i["field"] for i in c[0]["items"]] == ["cash_inr"]
    exp = {**base, O: {**base[O], "cash_inr": 2310}}       # status restored, good cash kept
    assert snap_report(exp, biz(store)) == []


def _deliver_all(store, bad_session="s-bad"):
    ids = order_ids()
    for oid in ids[:-1]:
        assert tools.mark_delivered(oid, "R-07", "s-good")["write_id"]
    res = tools.mark_delivered(ids[-1], "R-07", bad_session)   # the bad mark closes the day
    return res["write_id"], f"orders/{ids[-1]}", daysheet_path("R-07")


@pytest.mark.parametrize("run", RUNS)
def test_t6c_chain_undone_newest_first(store, snap_report, run):
    _deliver_all(store)
    ids = order_ids()
    opath, ds = f"orders/{ids[-1]}", daysheet_path("R-07")
    bad = [w for w in store.writes() if w["record_path"] == opath][0]["write_id"]
    before_bad = biz(store)
    before_bad[opath] = {**before_bad[opath], "status": "out_for_delivery"}
    before_bad[ds] = {**before_bad[ds], "status": "open", "cash_total_inr": None}
    assert store.get(ds)["status"] == "closed" and store.get(ds)["cash_total_inr"] == 0
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert res["ok"], res
    paths = [store.get(f"writes/{w}")["field"] for w in res["chain"]]
    assert paths == ["cash_total_inr", "status", "status"]   # dependents listed, newest first
    assert res["undone"] == res["chain"]
    assert snap_report(before_bad, biz(store)) == []


@pytest.mark.parametrize("run", RUNS)
def test_t6c_chain_stops_at_first_mismatch(store, snap_report, run):
    bad, opath, ds = _deliver_all(store)
    setf(store, ds, {"cash_total_inr": 500}, "dispatcher-1", "s-d")   # human fixed the total
    exp = biz(store)
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["undone"] == [] and res["conflict_id"]
    items = undo.conflicts()[0]["items"]
    assert [i["field"] for i in items] == ["cash_total_inr", "status", "status"]
    assert "not undone" in items[1]["why"] and "not undone" in items[2]["why"]
    assert snap_report(exp, biz(store)) == []


@pytest.mark.parametrize("run", RUNS)
def test_t6d_two_sessions_same_field(store, snap_report, run):
    base = biz(store)
    older = setf(store, O, {"status": "failed_attempt"}, "R-07", "s-1")
    newer = setf(store, O, {"status": "returned"}, "R-07", "s-2")
    exp = biz(store)
    res = undo.undo(older, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"] and res["undone"] == []
    assert snap_report(exp, biz(store)) == []
    assert undo.undo(newer, "dispatcher-1", "s-d")["ok"]
    assert store.get(O)["status"] == "failed_attempt"
    assert undo.undo(older, "dispatcher-1", "s-d")["ok"]
    assert undo.conflicts() == []                    # the refusal conflict is resolved
    assert snap_report(base, biz(store)) == []


def _book_and_cancel(store):
    sla = store.get(O)["sla_end"]
    booked = tools.book_reattempt("O-104", sla, "R-07", "s-good")
    assert booked["write_id"]
    slot_id = store.get(O)["reattempt_slot_id"]
    before = biz(store)
    bad = tools.cancel_order("O-104", "R-07", "s-bad")
    assert bad["write_id"] and store.get(O) is None and store.get(f"slots/{slot_id}") is None
    return bad["write_id"], slot_id, sla, before


@pytest.mark.parametrize("run", RUNS)
def test_t6e_cancel_undo_recreates_same_ids(store, snap_report, run):
    bad, slot_id, _, before = _book_and_cancel(store)
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert res["ok"] and len(res["undone"]) == 2, res
    assert store.get(f"slots/{slot_id}")["order_id"] == "O-104"
    assert snap_report(before, biz(store)) == []


@pytest.mark.parametrize("run", RUNS)
def test_t6e_rebooked_slot_conflicts(store, snap_report, run):
    bad, slot_id, sla, _ = _book_and_cancel(store)
    assert tools.execute({"tool": "book_reattempt", "order_id": "O-103", "slot": sla},
                         "dispatcher-1", "s-d")["write_id"]
    exp = biz(store)
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"] and res["undone"] == []
    assert "rebooked" in undo.conflicts()[0]["items"][0]["why"]
    assert snap_report(exp, biz(store)) == []


@pytest.mark.parametrize("run", RUNS)
def test_t6e_order_id_taken_conflicts(store, snap_report, run):
    bad, _, _, before = _book_and_cancel(store)
    store.backend.raw_put(O, {**before[O], "note": "re-imported", "version": 1})
    exp = biz(store)
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"]
    assert snap_report(exp, biz(store)) == []


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("edit", ["value", "version"])
def test_t6f_backend_edit_outside_log(store, snap_report, run, edit):
    bad = setf(store, O, {"status": "failed_attempt"}, "R-07", "s-bad")
    doc = store.backend.raw_get(O)
    if edit == "value":     # someone types straight into the console, same field
        doc["status"] = "returned_to_hub"
    else:                   # another field, version bumped by the outside tool
        doc["note"] = "edited in console"
        doc["version"] += 1
    store.backend.raw_put(O, doc)
    exp = biz(store)
    n_writes = len(store.writes())
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"] and res["undone"] == []
    assert ("outside" in res["why"]) or ("outside" in undo.conflicts()[0]["items"][0]["why"])
    assert len([w for w in store.writes() if w["kind"] != "meta"]) == n_writes
    assert snap_report(exp, biz(store)) == []


def test_undo_twice_refused(store):
    bad = setf(store, O, {"status": "failed_attempt"}, "R-07", "s")
    assert undo.undo(bad, "d", "s")["ok"]
    res = undo.undo(bad, "d", "s")
    assert not res["ok"] and res["why"] == "already undone"


def test_f2_chain_conflict_writes_nothing_but_the_conflict(store, snap_report):
    bad, opath, ds = _deliver_all(store)
    setf(store, ds, {"status": "reopened"}, "dispatcher-1", "s-d")   # older step now fails
    exp = biz(store)
    res = undo.undo(bad, "dispatcher-1", "s-d")
    assert not res["ok"] and res["undone"] == [] and res["conflict_id"]
    assert snap_report(exp, biz(store)) == []          # cash total not wiped, order still delivered
    assert len(undo.conflicts()[0]["items"]) == 3


def test_f3_undo_of_undo_is_refused_cleanly(store, snap_report):
    bad = setf(store, O, {"status": "delivered"}, "R-07", "s-bad")
    undo_id = undo.undo(bad, "dispatcher-1", "s-d")["undone"]
    redo = [w for w in store.writes() if w["undoes"] == bad][0]["write_id"]
    exp = biz(store)
    res = undo.undo(redo, "dispatcher-1", "s-d")
    assert not res["ok"] and res["conflict_id"] is None and "redo is not supported" in res["why"]
    assert undo_id == [bad] and undo.conflicts() == []
    assert snap_report(exp, biz(store)) == []
