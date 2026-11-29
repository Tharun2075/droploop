"""Synthetic seed data: one rider, twelve orders, one open day sheet.

All names, flats and amounts are made up. Seeded straight into the backend
(version 1, no log entry): the log starts at the first real write.
"""
from __future__ import annotations

import datetime as dt

RIDER_ID = "R-07"

# (flat, area, cod_inr, sla_end hh:mm); cod 0 = prepaid
_ORDERS = [
    ("A-101", "Lakeview Towers", 1240, "13:00"),
    ("B-302", "Lakeview Towers", 0, "13:00"),
    ("C-12", "Green Park Lane", 560, "14:00"),
    ("D-404", "Sunrise Residency", 2310, "14:00"),
    ("E-7", "Sunrise Residency", 0, "15:00"),
    ("F-210", "Palm Grove", 899, "15:00"),
    ("G-55", "Palm Grove", 1500, "16:00"),
    ("H-901", "Hill View", 320, "17:00"),
    ("J-18", "Hill View", 0, "17:00"),
    ("K-603", "Metro Heights", 4780, "18:00"),
    ("L-22", "Metro Heights", 150, "19:00"),
    ("M-808", "Old Market Road", 999, "20:00"),
]


def day() -> str:
    return dt.date.today().isoformat()


def order_ids() -> list[str]:
    return [f"O-{101 + i}" for i in range(len(_ORDERS))]


def daysheet_path(rider_id: str = RIDER_ID, date: str | None = None) -> str:
    return f"daysheets/{rider_id}-{date or day()}"


def seed(store) -> None:
    b = store.backend
    d = day()
    b.raw_put(f"riders/{RIDER_ID}", {"rider_id": RIDER_ID, "name": "Ramesh", "version": 1})
    for oid, (flat, area, cod, sla) in zip(order_ids(), _ORDERS):
        b.raw_put(f"orders/{oid}", {
            "order_id": oid, "rider_id": RIDER_ID, "flat": flat, "area": area,
            "cod_inr": cod, "sla_end": f"{d}T{sla}", "status": "out_for_delivery",
            "cash_inr": None, "note": "", "reattempt_slot_id": None, "version": 1,
        })
    b.raw_put(daysheet_path(RIDER_ID, d), {
        "rider_id": RIDER_ID, "date": d, "status": "open", "cash_total_inr": None,
        "version": 1,
    })
