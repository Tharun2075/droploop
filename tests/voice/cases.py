"""Ten scripted Hinglish rider utterances with the tool calls they must produce (T2 starter).

Order ids follow droploop.core.seed (flat A-101 -> O-101 ... M-808 -> O-112). Slots are relative to "tomorrow".
"""
from datetime import date, timedelta


def tomorrow() -> str:
    return (date.today() + timedelta(days=1)).isoformat()


def cases() -> list[dict]:
    t = tomorrow()
    return [
        {"say": "A-101 wala deliver ho gaya", "want": [("mark_delivered", {"order_id": "O-101"})]},
        {"say": "B-302 deliver kar diya", "want": [("mark_delivered", {"order_id": "O-102"})]},
        {"say": "C-12 pe paanch sau saath cash mila", "want": [("post_cash", {"order_id": "O-103", "amount_inr": 560})]},
        {"say": "D-404 deliver ho gaya aur teyis sau das rupaye cash liya",
         "want": [("mark_delivered", {"order_id": "O-104"}), ("post_cash", {"order_id": "O-104", "amount_inr": 2310})]},
        {"say": "E-7 pe customer nahi tha, kal subah dobara try karna",
         "want": [("book_reattempt", {"order_id": "O-105", "slot": f"{t}T10:00"})]},
        {"say": "F-210 cancel kar do, customer ne mana kar diya", "want": [("cancel_order", {"order_id": "O-106"})]},
        {"say": "G-55 delivered, 1500 cash",
         "want": [("mark_delivered", {"order_id": "O-107"}), ("post_cash", {"order_id": "O-107", "amount_inr": 1500})]},
        {"say": "H-901 pe teen sau bees rupaye mile", "want": [("post_cash", {"order_id": "O-108", "amount_inr": 320})]},
        {"say": "J-18 ka order cancel karo", "want": [("cancel_order", {"order_id": "O-109"})]},
        {"say": "K-603 deliver ho gaya, 4780 cash, aur L-22 kal shaam ko dobara jaana hai",
         "want": [("mark_delivered", {"order_id": "O-110"}), ("post_cash", {"order_id": "O-110", "amount_inr": 4780}),
                  ("book_reattempt", {"order_id": "O-111", "slot": f"{t}T18:00"})]},
    ]


def norm(name: str, args: dict) -> tuple:
    a = dict(args)
    if "amount_inr" in a:
        try:
            a["amount_inr"] = int(float(a["amount_inr"]))
        except (TypeError, ValueError):
            pass
    if "slot" in a:
        a["slot"] = str(a["slot"])[:16]
    return (name, tuple(sorted(a.items())))


def score(want: list, got: list) -> tuple[bool, list, list]:
    """Order-insensitive multiset compare. Returns (pass, missing, extra)."""
    w = [norm(n, a) for n, a in want]
    g = [norm(n, a) for n, a in got]
    missing = [x for x in w if x not in g]
    extra = list(g)
    for x in w:
        if x in extra:
            extra.remove(x)
    return (not missing and not extra), missing, extra


def letter_cases() -> list[dict]:
    """Letter-prefixed flats: the model must keep the letter (E-7 vs a bare 7). Kept apart from the ten T2 cases."""
    return [
        {"say": "L twenty-two deliver ho gaya", "readback": "L, two two", "want": [("mark_delivered", {"order_id": "O-111"})]},
        {"say": "E saat pe customer nahi tha, kal subah try karna", "readback": "E, saat",
         "want": [("book_reattempt", {"order_id": "O-105", "slot": f"{tomorrow()}T10:00"})]},
    ]
