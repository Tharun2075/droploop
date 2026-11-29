"""Order ids vs flats: "O-101 ka cash 1500 liya" must never come back as "Flat A-101".

COST-IF-WRONG: wrong cash posted to the wrong order in front of judges vs COST-OF-CHECK: 3 tests.
"""
from droploop.core import tools
from droploop.voice import core_api, live

R = "rider:R-07"


def test_order_id_O101_is_an_order_and_write_speaks_tool_id(store):
    r = tools.lookup_order("O-101", store)
    assert r["ok"] and r["order_id"] == "O-101" and r["matched_by"] == "order_id"
    assert r["read_back"] == "O-101 (flat A-101)"
    w = tools.post_cash("O-101", 1240, R, "s1", store)
    assert w["ok"] and w["order_id"] == "O-101" and w["flat"] == "A-101"


def test_flat_A101_is_a_flat_that_maps_to_its_order(store):
    r = tools.lookup_order("A-101", store)
    assert r["ok"] and r["order_id"] == "O-101" and r["matched_by"] == "spoken flat"
    assert r["flat"] == "A-101"
    w = tools.mark_delivered("A-101", R, "s1", store)
    assert w["ok"] and w["order_id"] == "O-101"  # the reply says O-101, not "A-101"


def test_fuzzy_o_one_oh_one_resolves_to_O101(store):
    for spoken in ("o one oh one", "order O 101", "O-1O1", "o 1 0 1"):
        r = tools.lookup_order(spoken, store)
        assert r["ok"] and r["order_id"] == "O-101", spoken


def test_not_exact_id_returns_candidates_and_never_writes(store):
    r = tools.lookup_order("101", store)  # letter lost: O-101 or flat A-101? ask
    assert not r["ok"] and r["candidates"][0]["order_id"] == "O-101" and "?" in r["ask"]
    before = store.get("orders/O-104")
    w = tools.post_cash("O-1044", 1500, R, "s1", store)
    assert not w["ok"] and w["write_id"] is None and w["queued_id"] is None
    assert any(c["order_id"] == "O-104" for c in w["candidates"]) and w["ask"]
    assert store.get("orders/O-104") == before


def test_live_has_lookup_and_prompt_separates_orders_from_flats(store):
    assert "lookup_order" in core_api.TOOL_NAMES
    res = core_api.call_tool("lookup_order", {"spoken": "o one oh one"}, R, "s1")
    assert res["ok"] and res["order_id"] == "O-101"
    p = live.system_prompt()
    assert 'Orders are "O-<n>"' in p and "lookup_order" in p
    assert "read back every flat number" not in p


def test_cash_only_is_not_delivery_in_every_prompt(store):
    # "O-101 ka cash 1500 liya" must post cash only (ADK eval order_id_not_flat, 2026-11-29).
    from droploop.agent import agent as A
    from droploop.core.tool_schemas import DECLARATIONS, STATED_ONLY_RULE
    assert "cash alone is not delivery" in STATED_ONLY_RULE and "delivered bhi" in STATED_ONLY_RULE
    assert STATED_ONLY_RULE in live.system_prompt()
    assert STATED_ONLY_RULE in A.closeout_instruction(None)
    md = next(d for d in DECLARATIONS if d["name"] == "mark_delivered")
    assert "cash collected alone is not delivery" in md["description"]
    assert "cash collected alone is not delivery" in A.mark_delivered.__doc__


def test_cash_result_asks_delivered_but_never_marks(store):
    # Live 2026-11-29: post_cash only, but the voice model said "Aur kuch?" instead of asking.
    r = tools.post_cash("O-101", 1240, "rider:R-07", "s1", store)
    assert r["ok"] and r["next_ask"] == "O-101 delivered bhi hua?"
    assert store.get("orders/O-101")["status"] == "out_for_delivery"
