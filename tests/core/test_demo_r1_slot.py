"""Demo line R1 asks for a re-attempt "aaj dopahar ek baje" on O-104: it must pass the verifier, not queue."""
from droploop.core import seed, verifier


def test_r1_slot_inside_sla(store):
    for slot in ("13:00", "14:00"):  # "ek baje" -> 13:00; plain "dopahar" -> 14:00 = sla_end, still inside
        r = verifier.check({"tool": "book_reattempt", "order_id": "O-104", "slot": f"{seed.day()}T{slot}"}, store)
        assert r["risk"] == "ok", r


def test_round1_slot_still_queues(store):
    r = verifier.check({"tool": "book_reattempt", "order_id": "O-104", "slot": f"{seed.day()}T18:00"}, store)
    assert r["risk"] == "needs_approval"
