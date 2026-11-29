"""Per-turn latency log (logs/latency.jsonl). Timestamps only; never audio or transcripts."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

LOG_PATH = Path(os.environ.get("DROPLOOP_LATENCY_LOG", "logs/latency.jsonl"))
_lock = threading.Lock()


def now_ms() -> float:
    return time.time() * 1000.0


def write(rec: dict) -> None:
    rec = {"ts_ms": round(now_ms(), 1), **rec}
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _lock, LOG_PATH.open("a") as f:
        f.write(json.dumps(rec) + "\n")


class Turn:
    """Server-side view of one rider turn: speech end -> first audio byte, and tool time."""

    def __init__(self, session_id: str, n: int, model: str, source: str):
        self.session_id, self.n, self.model, self.source = session_id, n, model, source
        self.t_speech_end = now_ms()
        self.t_first_audio: float | None = None
        self.t_first_tool: float | None = None
        self.tools: list[dict] = []
        self.interrupted = False
        self.unsaved_claim = False  # voice claimed a write with no write tool success (claim_guard)
        self.stages: dict[str, float] = {}  # first server message / input transcript / output transcript, ms after speech end

    def mark(self, stage: str) -> None:
        self.stages.setdefault(stage, round(now_ms() - self.t_speech_end, 1))

    def first_audio(self) -> bool:
        if self.t_first_audio is None:
            self.t_first_audio = now_ms()
            return True
        return False

    def record(self) -> dict:
        e2fa = None if self.t_first_audio is None else round(self.t_first_audio - self.t_speech_end, 1)
        return {"kind": "server", "session_id": self.session_id, "turn": self.n, "model": self.model,
                "source": self.source, "t_speech_end_ms": round(self.t_speech_end, 1), "e2fa_ms": e2fa,
                "speech_end_to_tool_call_ms": None if self.t_first_tool is None else round(self.t_first_tool - self.t_speech_end, 1),
                "tool_ms": round(sum(t["ms"] for t in self.tools), 1) if self.tools else None,
                "tools": self.tools, "interrupted": self.interrupted, "unsaved_claim": self.unsaved_claim, "stages": self.stages}
