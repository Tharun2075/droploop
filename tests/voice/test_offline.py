"""Offline voice-layer tests: no network, no API key."""
import json

from fastapi.testclient import TestClient

from droploop.core import reset_store
from droploop.voice import core_api, live
from tests.voice.cases import cases, score


def setup_function(_):
    reset_store()


def test_ten_cases_map_to_seeded_orders():
    ids = {o["order_id"] for o in core_api.list_orders()}
    cs = cases()
    assert len(cs) == 10
    for c in cs:
        for name, args in c["want"]:
            assert name in core_api.TOOL_NAMES and args["order_id"] in ids


def test_score_is_order_insensitive_and_strict():
    want = [("mark_delivered", {"order_id": "O-1"}), ("post_cash", {"order_id": "O-1", "amount_inr": 5})]
    assert score(want, list(reversed(want)))[0]
    assert score(want, [("post_cash", {"order_id": "O-1", "amount_inr": 5.0}), want[0]])[0]
    ok, missing, extra = score(want[:1], want)
    assert not ok and extra and not missing


def test_declarations_build_and_prompt_lists_orders():
    tools = live.tool_declarations()
    names = {d.name for d in tools[0].function_declarations}
    assert names == set(core_api.TOOL_NAMES)
    p = live.system_prompt()
    assert "O-101 | flat A-101" in p and "haan" in p.lower()


def test_call_tool_writes_and_queues():
    r = core_api.call_tool("post_cash", {"order_id": "O-103", "amount_inr": 560.0}, "R-07", "s1")
    assert r["ok"] and r["write_id"]
    q = core_api.call_tool("post_cash", {"order_id": "O-104", "amount_inr": 100}, "R-07", "s1")
    assert q["queued_id"] and not q["write_id"]
    bad = core_api.call_tool("rm_rf", {}, "R-07", "s1")
    assert not bad["ok"]


def test_app_routes_and_privacy_text():
    import app
    c = TestClient(app.app)
    assert c.get("/healthz").json()["core_stub"] is False
    s = c.get("/api/state").json()
    assert len(s["orders"]) == 12
    rider = c.get("/").text
    for word in ("DPDP", "does not store audio", "no voiceprints", "asia-south1"):
        assert word.lower() in rider.lower(), word
    assert c.get("/dispatch").status_code == 200


def test_latency_write_appends_jsonl(tmp_path, monkeypatch):
    from droploop.voice import latency
    monkeypatch.setattr(latency, "LOG_PATH", tmp_path / "l.jsonl")
    latency.write({"src": "server", "turn": 1, "e2fa_ms": 412.0})
    rec = json.loads((tmp_path / "l.jsonl").read_text().splitlines()[-1])
    assert rec["turn"] == 1 and rec["e2fa_ms"] == 412.0


def test_cross_origin_post_refused():
    import app
    c = TestClient(app.app)
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", "s1")["write_id"]
    assert c.post(f"/api/undo/{w}", headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post(f"/api/undo/{w}", headers={"origin": "http://testserver"}).status_code == 200


def test_thinking_config_per_model(monkeypatch):
    monkeypatch.delenv("DROPLOOP_THINKING", raising=False)
    assert live.MODELS[0] == "gemini-3.1-flash-live-preview"
    assert live.thinking_config("gemini-3.1-flash-live-preview").thinking_level.value.lower() == "minimal"
    assert live.thinking_config("gemini-2.5-flash-native-audio-latest").thinking_budget == 0
    assert live.thinking_config("gemini-3.8-live") is None  # refuses both knobs
    monkeypatch.setenv("DROPLOOP_THINKING", "default")
    assert live.thinking_config("gemini-3.1-flash-live-preview") is None
    assert live.live_config(model="gemini-3.1-flash-live-preview").thinking_config is None


def test_turn_records_first_stage_only():
    from droploop.voice import latency
    t = latency.Turn("S-x", 1, "m", "voice")
    t.mark("first_msg")
    first = t.stages["first_msg"]
    t.mark("first_msg")
    assert t.record()["stages"] == {"first_msg": first}


def test_post_without_origin_needs_token(monkeypatch):
    import app
    c = TestClient(app.app)
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", "s1")["write_id"]
    monkeypatch.delenv("DROPLOOP_DISPATCH_TOKEN", raising=False)
    assert c.post(f"/api/undo/{w}").status_code == 403              # curl, no Origin
    monkeypatch.setenv("DROPLOOP_DISPATCH_TOKEN", "t0k")
    assert c.post(f"/api/undo/{w}", headers={"x-dispatch-token": "bad"}).status_code == 403
    assert c.post(f"/api/undo/{w}", headers={"x-dispatch-token": "t0k"}).status_code == 200


def test_unknown_ids_are_404():
    import app
    c = TestClient(app.app)
    h = {"origin": "http://testserver"}
    assert c.post("/api/queue/Q-none/approve", headers=h).status_code == 404
    assert c.post("/api/undo/W-none", headers=h).status_code == 404
    q = core_api.call_tool("post_cash", {"order_id": "O-104", "amount_inr": 100}, "R-07", "s1")["queued_id"]
    assert c.post(f"/api/queue/{q}/reject", headers=h).status_code == 200


class _FakeWS:
    def __init__(self):
        self.sent = []

    async def send_text(self, t):
        self.sent.append(json.loads(t))


def test_tool_call_cancellation_takes_effect_back():
    import asyncio
    from droploop.core import get_store, queue
    from droploop.voice.session import RiderSession
    rs = RiderSession(_FakeWS())
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", rs.session_id)
    q = core_api.call_tool("post_cash", {"order_id": "O-104", "amount_inr": 100}, "R-07", rs.session_id)
    rs.calls = {"c1": w, "c2": q}
    asyncio.run(rs.cancel_calls(["c1", "c2", "c-unknown"]))
    assert get_store().get("orders/O-101")["status"] != "delivered"
    assert queue.list("pending") == [] and queue.list(None)[0]["status"] == "rejected"
    kinds = [(m["type"], m["result"]["ok"]) for m in rs.ws.sent]
    assert kinds == [("tool_cancelled", True), ("tool_cancelled", True)] and rs.calls == {}


def test_letter_flat_cases_and_prompt_spell_the_letter():
    from tests.voice.cases import letter_cases
    ids = {o["order_id"]: o["flat"] for o in core_api.list_orders()}
    for c in letter_cases():
        assert c["readback"][0] in "EL" and c["readback"][1] == ","
        for name, args in c["want"]:
            assert args["order_id"] in ids and ids[args["order_id"]][0] == c["readback"][0]
    p = live.system_prompt()
    assert "E, two two" in p and "letter by letter" in p


def test_forged_origin_needs_token_when_set(monkeypatch):
    # curl can send Origin == Host; with a token set only the token counts.
    import app
    c = TestClient(app.app)
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", "s1")["write_id"]
    q = core_api.call_tool("post_cash", {"order_id": "O-104", "amount_inr": 100}, "R-07", "s1")["queued_id"]
    monkeypatch.setenv("DROPLOOP_DISPATCH_TOKEN", "t0k")
    forged = {"origin": "http://testserver"}
    assert c.post(f"/api/undo/{w}", headers=forged).status_code == 403
    assert c.post(f"/api/queue/{q}/approve", headers=forged).status_code == 403
    assert c.post(f"/api/undo/{w}", headers={**forged, "x-dispatch-token": "t0"}).status_code == 403
    assert c.get("/healthz").json()["dispatch_token"] is True
    import pytest
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/dispatch", headers=forged) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/dispatch?token=bad", headers=forged) as ws:
            ws.receive_json()


def test_right_token_passes_whatever_origin(monkeypatch):
    import app
    c = TestClient(app.app)
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", "s1")["write_id"]
    q = core_api.call_tool("post_cash", {"order_id": "O-104", "amount_inr": 100}, "R-07", "s1")["queued_id"]
    monkeypatch.setenv("DROPLOOP_DISPATCH_TOKEN", "t0k")
    h = {"origin": "https://evil.example", "x-dispatch-token": "t0k"}
    assert c.post(f"/api/queue/{q}/approve", headers=h).status_code == 200
    assert c.post(f"/api/undo/{w}", headers={"x-dispatch-token": "t0k"}).status_code == 200
    with c.websocket_connect("/ws/dispatch?token=t0k", headers={"origin": "http://testserver"}) as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_cloud_run_refuses_no_origin_rider_socket(monkeypatch):
    import pytest
    from starlette.websockets import WebSocketDisconnect
    import app
    monkeypatch.setenv("K_SERVICE", "droploop")
    assert not app.same_origin({"host": "x.run.app"})
    assert app.same_origin({"host": "x.run.app", "origin": "https://x.run.app"})
    c = TestClient(app.app)
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws/rider") as ws:
            ws.receive_json()
    assert e.value.code == 1008
    monkeypatch.delenv("K_SERVICE")
    assert app.same_origin({"host": "localhost:8080"})  # local demo unchanged


def test_local_mode_unchanged_without_token(monkeypatch):
    import app
    monkeypatch.delenv("DROPLOOP_DISPATCH_TOKEN", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    c = TestClient(app.app)
    w = core_api.call_tool("mark_delivered", {"order_id": "O-101"}, "R-07", "s1")["write_id"]
    assert c.get("/healthz").json()["dispatch_token"] is False
    assert c.post(f"/api/undo/{w}").status_code == 403
    assert c.post(f"/api/undo/{w}", headers={"origin": "http://testserver"}).status_code == 200
    with c.websocket_connect("/ws/dispatch") as ws:
        assert ws.receive_json()["type"] == "snapshot"


def test_tool_response_goes_before_dispatcher_broadcast(monkeypatch):
    """The model gets its tool answer first; the dispatcher broadcast is off the audio path."""
    import asyncio
    from types import SimpleNamespace as NS
    from droploop.voice import session as sess
    order = []

    async def changed(_):
        order.append("hub")

    class _Live:
        async def send_tool_response(self, function_responses):
            order.append("tool_response")

    monkeypatch.setattr(sess.hub, "changed", changed)
    rs = sess.RiderSession(_FakeWS())
    fc = NS(id="c1", name="mark_delivered", args={"order_id": "O-101"})
    m = NS(server_content=None, tool_call=NS(function_calls=[fc]), tool_call_cancellation=None, go_away=None)
    asyncio.run(rs._handle(_Live(), m))
    assert order == ["tool_response", "hub"]


def test_prompt_acks_before_writes():
    p = live.system_prompt()
    assert "FIRST say a 2-3 word ack" in p and "Never say \"ho gaya\"" in p


def test_claim_guard_flags_done_without_write():
    from droploop.voice.claim_guard import unsaved_claim
    # the two real misses from the latency probes (2026-11-29)
    assert unsaved_claim("Theek hai, likh raha hoon. O-108 delivered, confirm ho gaya", False)
    assert unsaved_claim("O, one zero seven delivered ho gaya. Cash nahi aaya kya? Bata do, main update kar dunga.", False)
    assert unsaved_claim("Haan, O-107 delivered mark ho gaya hai. Kuch aur?", False)
    assert unsaved_claim("Cash 450 save ho gaya.", False)
    # not claims: a write succeeded, a read-back question, an honest refusal, the ack, an earlier write
    assert not unsaved_claim("Haan, O-107 delivered mark ho gaya hai. Kuch aur?", True)
    assert not unsaved_claim("O-102 (flat B, three zero two) delivered ho gaya. Sahi hai?", False)
    assert not unsaved_claim("O-101 delivered, cash 1500 rupees. Sahi hai ?", False)
    assert not unsaved_claim("O-112 (flat M, eight zero eight) pehle se delivered tha. Kuch aur?", False)
    assert not unsaved_claim("Theek hai, likh raha hoon.", False)
    assert not unsaved_claim("Haan, O-101 delivered ho gaya tha.", False, {"O-101"})
    assert unsaved_claim("Haan, O-102 delivered ho gaya.", False, {"O-101"})


def test_session_guard_shows_not_saved(monkeypatch):
    """Server side: claim in the output transcript + no successful write -> unsaved_claim event; a real write -> none."""
    import asyncio
    from types import SimpleNamespace as NS
    from droploop.voice import session as sess

    async def changed(_):
        pass

    class _Live:
        async def send_tool_response(self, function_responses):
            pass

    monkeypatch.setattr(sess.hub, "changed", changed)
    monkeypatch.setattr(sess.latency, "write", lambda rec: None)

    def sc(text=None, done=False):
        return NS(server_content=NS(interrupted=False, input_transcription=None, model_turn=None, turn_complete=done,
                                    output_transcription=NS(text=text) if text else None),
                  tool_call=None, tool_call_cancellation=None, go_away=None)

    rs = sess.RiderSession(_FakeWS())
    rs._new_turn("text")
    asyncio.run(rs._handle(_Live(), sc("Theek hai, likh raha hoon. O-108 delivered, ")))
    asyncio.run(rs._handle(_Live(), sc("confirm ho gaya", done=True)))
    flags = [e for e in rs.ws.sent if e["type"] == "unsaved_claim"]
    assert flags and flags[0]["text"] == "NOT saved - please confirm again"
    done = [e for e in rs.ws.sent if e["type"] == "turn_done"][-1]
    assert done["server"]["unsaved_claim"] is True

    rs.ws.sent.clear()
    rs._new_turn("text")
    fc = NS(id="c9", name="mark_delivered", args={"order_id": "O-101"})
    asyncio.run(rs._handle(_Live(), NS(server_content=None, tool_call=NS(function_calls=[fc]),
                                       tool_call_cancellation=None, go_away=None)))
    asyncio.run(rs._handle(_Live(), sc("O-101 delivered ho gaya.", done=True)))
    assert not [e for e in rs.ws.sent if e["type"] == "unsaved_claim"]
    assert [e for e in rs.ws.sent if e["type"] == "turn_done"][-1]["server"]["unsaved_claim"] is False

    # barge-in cancels the write (undone): a later claim in the same turn is flagged again
    rs.ws.sent.clear()
    rs._new_turn("text")
    asyncio.run(rs._handle(_Live(), NS(server_content=None, tool_call=NS(function_calls=[NS(id="c10", name="mark_delivered", args={"order_id": "O-102"})]),
                                       tool_call_cancellation=None, go_away=None)))
    asyncio.run(rs.cancel_calls(["c10"]))
    assert [e for e in rs.ws.sent if e["type"] == "tool_cancelled"]  # the write had succeeded and was undone
    asyncio.run(rs._handle(_Live(), sc("O-102 delivered ho gaya.", done=True)))
    assert [e for e in rs.ws.sent if e["type"] == "unsaved_claim"]


def test_prompt_reads_back_from_list_then_checks():
    p = live.system_prompt()
    assert "speak the read-back from that row RIGHT AWAY" in p and "Say the read-back ONCE" in p
    assert "O-101 is never A-101" in p and "NOT saved" in p
    assert "O-101 | flat" in p  # the list the read-back is spoken from


def test_rider_js_shows_unsaved_claim():
    from pathlib import Path
    js = Path("web/rider.js").read_text()
    assert "case 'unsaved_claim'" in js and "console.warn" in js and "'sys warn'" in js
