"""Gemini function declarations for the rider tools.

Names and model-facing args match droploop.core.tools.*. `actor` and
`session_id` are NOT model args: the server fills them from the live session.
Types use the Gemini API Schema enum (OBJECT, STRING, INTEGER).
"""
from __future__ import annotations

# Orders and flats are two different ids; the agent reads back what lookup_order returned.
ID_RULE = ("Order ids look like O-<n> (O-101); flats look like a letter + number (A-101, C-12); they are "
           "different things. For every id the rider says, call lookup_order first and read back the "
           "order_id it returns, e.g. \"O-101, cash Rs 1500 - sahi hai?\" (add the flat in brackets if "
           "the rider said a flat). Never say \"flat\" for an O- id. If lookup_order gives candidates "
           "instead of one order, ask the rider which one; never guess.")

# One rule for every prompt (agent, live voice, tool docs): write only what the rider said.
STATED_ONLY_RULE = ("Write only the actions the rider said; cash alone is not delivery. \"O-101 ka cash 1500 liya\" "
                    "is post_cash(O-101, 1500) only: read back and confirm only the cash, never add mark_delivered. "
                    "Call mark_delivered only when the rider says it was delivered (\"de diya\", \"delivered\", "
                    "\"done\"). When the cash result has next_ask, speak it right after the cash confirmation "
                    "(\"O-101 delivered bhi hua?\") and wait for a new read-back before marking it.")

# One rule for every prompt (agent, live voice, tool docs): the letter is part of the flat.
FLAT_SPELL_RULE = ("A flat or house number with a letter prefix (E22, D-404) is read back letter by "
                   "letter, then the digits one by one or as a number: \"E, two two\" / \"E, "
                   "baaees\" never just \"22\". Always say the letter, keep it in every later "
                   "read-back, and if the rider's letter is unclear ask \"E as in Echo?\" before calling.")

_READ_BACK = ("Before calling, read the order number{extra} back to the rider in one short "
              "sentence and call only after the rider says yes. If the rider corrects you, "
              "use the corrected value. " + FLAT_SPELL_RULE)

_ORDER_ID = {"type": "STRING",
             "description": "Order id exactly as in the rider's list, e.g. 'O-104'. If the rider "
                            "names a flat (e.g. 'D-404'), map it to that order id first; the flat letter is "
                            "part of the number, never drop it."}

DECLARATIONS: list[dict] = [
    {
        "name": "mark_delivered",
        "description": "Mark one order as delivered to the customer. Only when the rider says it "
                       "was delivered; cash collected alone is not delivery. "
                       + _READ_BACK.format(extra=""),
        "parameters": {"type": "OBJECT", "properties": {"order_id": _ORDER_ID},
                       "required": ["order_id"]},
    },
    {
        "name": "post_cash",
        "description": "Record cash-on-delivery money the rider collected for one order. This "
                       "only records the amount; it never moves money. Amounts differing from "
                       "the expected COD by more than Rs 100 go to a dispatcher for approval. "
                       + _READ_BACK.format(extra=" and the amount in rupees (say it as a number, "
                                                 "e.g. 'twelve hundred forty rupees, 1240')"),
        "parameters": {"type": "OBJECT", "properties": {
            "order_id": _ORDER_ID,
            "amount_inr": {"type": "INTEGER",
                           "description": "Whole rupees collected, e.g. 1240. Convert Hindi or "
                                          "Hinglish number words to digits."},
        }, "required": ["order_id", "amount_inr"]},
    },
    {
        "name": "book_reattempt",
        "description": "Book a new delivery attempt slot for an order the rider could not "
                       "deliver. Slots after the order's SLA end go to a dispatcher for approval. "
                       + _READ_BACK.format(extra=" and the day and time of the slot"),
        "parameters": {"type": "OBJECT", "properties": {
            "order_id": _ORDER_ID,
            "slot": {"type": "STRING",
                     "description": "Local date-time in ISO format, e.g. '2026-11-29T18:30'."},
        }, "required": ["order_id", "slot"]},
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order (customer refused or address invalid). This removes the "
                       "order and its re-attempt slot; it can be undone from the log. "
                       + _READ_BACK.format(extra=""),
        "parameters": {"type": "OBJECT", "properties": {"order_id": _ORDER_ID},
                       "required": ["order_id"]},
    },
]

TOOL_NAMES = [d["name"] for d in DECLARATIONS]

# Read-only: never writes, so it needs no read-back before it is called.
LOOKUP_DECLARATION: dict = {
    "name": "lookup_order",
    "description": "Find ONE order in today's list from what the rider said (an order id like "
                   "'O-101' or 'o one oh one', or a flat like 'A-101'). Returns order_id, flat and "
                   "read_back on a unique match; otherwise ok=false with candidates and an ask line: "
                   "ask the rider which one, never guess. Read-only, call it before every read-back.",
    "parameters": {"type": "OBJECT", "properties": {
        "spoken": {"type": "STRING",
                   "description": "The id exactly as the rider said or typed it, e.g. 'O-101', "
                                  "'o one oh one', 'A-101', '101'."}}, "required": ["spoken"]},
}
LIVE_DECLARATIONS: list[dict] = [LOOKUP_DECLARATION, *DECLARATIONS]
