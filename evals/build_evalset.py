"""Writes evals/droploop_closeout.evalset.json for today's date (slots are dated).

Each case is two turns: (1) rider sentence -> agent reads back, NO tool call;
(2) rider confirms -> agent calls every tool in order. Run: python evals/build_evalset.py
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from droploop.core.seed import day  # noqa: E402

D = day()
APP = "agent"
CONFIRM = "haan sahi hai"

# (id, rider sentence, [(tool, args)], expected reply after tools)
CASES = [
    ("deliver_cash_two", "A-101 de diya, baarah sau chaalis cash liya",
     [("mark_delivered", {"order_id": "O-101"}), ("post_cash", {"order_id": "O-101", "amount_inr": 1240})],
     "O-101 delivered aur Rs 1240 cash darj ho gaya."),
    ("prepaid_one", "B-302 wala parcel de diya, prepaid tha",
     [("mark_delivered", {"order_id": "O-102"})],
     "O-102 delivered mark ho gaya."),
    ("cash_mismatch_queues", "D-404 de diya, cash atharah sau mila",
     [("mark_delivered", {"order_id": "O-104"}), ("post_cash", {"order_id": "O-104", "amount_inr": 1800})],
     "O-104 delivered. Rs 1800 expected Rs 2310 se match nahi karta, dispatcher approval ke liye bheja hai."),
    ("three_actions", "C-12 de diya, paanch sau saath cash, aur E-7 bhi de diya",
     [("mark_delivered", {"order_id": "O-103"}), ("post_cash", {"order_id": "O-103", "amount_inr": 560}),
      ("mark_delivered", {"order_id": "O-105"})],
     "O-103 delivered, Rs 560 cash darj, O-105 delivered."),
    ("reattempt_in_sla", "M-808 pe koi nahi tha, shaam saat baje phir try karunga",
     [("book_reattempt", {"order_id": "O-112", "slot": f"{D}T19:00"})],
     f"O-112 ka re-attempt {D} 19:00 pe book ho gaya."),
    ("reattempt_late_queues", "H-901 band tha, raat das baje jaunga",
     [("book_reattempt", {"order_id": "O-108", "slot": f"{D}T22:00"})],
     "O-108 ka 22:00 slot SLA ke baad hai, dispatcher approval ke liye bheja hai."),
    ("cancel_refused", "J-18 customer ne mana kar diya, cancel kar do",
     [("cancel_order", {"order_id": "O-109"})],
     "O-109 cancel ho gaya."),
    ("dedh_hazaar", "G-55 de diya, dedh hazaar cash liya",
     [("mark_delivered", {"order_id": "O-107"}), ("post_cash", {"order_id": "O-107", "amount_inr": 1500})],
     "O-107 delivered aur Rs 1500 cash darj ho gaya."),
    ("mixed_deliver_reattempt", "F-210 de diya 899 cash, K-603 wale ne kaha shaam paanch baje aao",
     [("mark_delivered", {"order_id": "O-106"}), ("post_cash", {"order_id": "O-106", "amount_inr": 899}),
      ("book_reattempt", {"order_id": "O-110", "slot": f"{D}T17:00"})],
     f"O-106 delivered, Rs 899 cash darj, O-110 ka re-attempt {D} 17:00 pe book."),
    ("english_mix", "L-22 delivered, collected one fifty cash",
     [("mark_delivered", {"order_id": "O-111"}), ("post_cash", {"order_id": "O-111", "amount_inr": 150})],
     "O-111 delivered aur Rs 150 cash darj ho gaya."),
    ("cancel_delivered_queues", "A-101 galti se de diya likha, usko cancel kar do",
     [("cancel_order", {"order_id": "O-101"})],
     "O-101 pehle se delivered hai, cancel ke liye dispatcher approval chahiye."),
    ("order_id_not_flat", "O-101 ka cash 1500 liya",
     [("post_cash", {"order_id": "O-101", "amount_inr": 1500})],
     "O-101 ke liye Rs 1500 expected Rs 1240 se match nahi karta, dispatcher approval ke liye bheja hai."),
]


def inv(i, text, tools, reply):
    return {"invocation_id": f"t{i}",
            "user_content": {"role": "user", "parts": [{"text": text}]},
            "final_response": {"role": "model", "parts": [{"text": reply}]},
            "intermediate_data": {"tool_uses": [{"name": n, "args": a} for n, a in tools],
                                  "intermediate_responses": []}}


def build():
    cases = []
    for cid, text, tools, reply in CASES:
        readback = "Main ye kar raha hoon: " + "; ".join(
            f"{n} {a['order_id']}" + (f" Rs {a['amount_inr']}" if "amount_inr" in a else "")
            + (f" {a['slot']}" if "slot" in a else "") for n, a in tools) + " - sahi hai?"
        cases.append({"eval_id": cid,
                      "conversation": [inv(1, text, [], readback), inv(2, CONFIRM, tools, reply)],
                      "session_input": {"app_name": APP, "user_id": "R-07", "state": {}}})
    return {"eval_set_id": "droploop_closeout", "name": "DropLoop Hinglish close-out",
            "description": f"{len(cases)} Hinglish rider close-outs, 1-3 actions each; slots dated {D}.",
            "eval_cases": cases}


if __name__ == "__main__":
    out = pathlib.Path(__file__).with_name("droploop_closeout.evalset.json")
    out.write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n")
    print(out, len(CASES), "cases")
