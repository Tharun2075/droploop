"""Server-side guard: the voice may never claim a write that did not happen.

At the end of each turn the session checks the agent's output transcript. If it says a
write is done ("ho gaya", "delivered", "saved", "likh diya" ...) and no write tool
succeeded in that turn, the rider page shows NOT_SAVED and the server logs it.
Read-back questions ("O-101 delivered, sahi hai?") and honest refusals ("pehle se
delivered tha") are not claims. A claim about orders already written earlier in this
session is not flagged either.
"""
from __future__ import annotations

import re

NOT_SAVED = "NOT saved - please confirm again"

_CLAIM = re.compile(
    r"\b(ho gaya|ho gayi|ho gaye|ho chuka|kar diya|kar di|kar dia|likh diya|likh di|likh liya|save ho|saved?|"
    r"mark ho|marked|delivered|confirm ho|confirmed|record ho|recorded|book ho|booked|cancel ho|cancelled|"
    r"post ho|posted|jama ho|done)\b")
# A read-back asks the rider to confirm; it is not a claim.
_READBACK = re.compile(r"\b(sahi hai|sahi|theek hai|thik hai|correct|right|ok|na)\s*[?？]")
# Honest status / failure lines.
_HONEST = re.compile(r"\b(pehle se|already|nahi hua|nahi ho|nahi hui|ho nahi|failed|fail ho|nahi kar)\b")
_ORDER = re.compile(r"\bo\s*-?\s*(\d{3})\b")


def write_ok(name: str, result: dict, read_tools=("lookup_order",)) -> bool:
    """A write tool that wrote (write_id / ok) or queued for the dispatcher (queued_id)."""
    return name not in read_tools and bool(result.get("ok") or result.get("write_id") or result.get("queued_id"))


def order_ids(text: str) -> set[str]:
    return {"O-" + d for d in _ORDER.findall(text.lower())}


def unsaved_claim(transcript: str, wrote_this_turn: bool, written_before: set[str] = frozenset()) -> bool:
    t = " ".join(transcript.lower().split())
    if wrote_this_turn or not _CLAIM.search(t):
        return False
    if _READBACK.search(t) or _HONEST.search(t):
        return False
    ids = order_ids(t)
    if ids and ids <= set(written_before):
        return False
    return True
