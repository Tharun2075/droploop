"""T1/T4 runner: plays spoken WAV clips into /ws/rider the way the browser does (start, 16 kHz PCM16 at real-time pace, stop).

Clips are made with macOS `say` (voice Rishi, en_IN reading romanised Hinglish) unless --clips points at a folder of
16 kHz mono PCM16 WAVs with the same names. Synthetic speech only; no real rider audio is used or stored.

T1: speech end -> first agent audio byte (ms), client side, per turn, over 10 distinct Hinglish clips (T1_LINES);
    median and p90 are nearest-rank.
T4: barge-in. Rider says "flat C-12 pe cash saadhe chaar sau mila" (450); as soon as the agent starts its read-back the
    rider presses talk again and says "nahi nahi, paanch sau saath" (560, the seeded COD); then "haan". Pass = server
    sends "interrupted", post_cash is called with 560 and never with 450, and /api/state shows cash_inr 560 for O-103.

Usage: python tools/t1_t4_runner.py --base http://127.0.0.1:8080 [--t1 5] [--out report.json]
"""
import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

import websockets

T1_LINES = [  # 10 distinct Hinglish utterances about the seeded orders (droploop/core/seed.py)
    "Flat B 302 deliver ho gaya.",
    "Flat A 101 pe cash, barah sau chaalis mila.",
    "D 404 wala phone nahi utha raha, kal shaam try karo.",
    "E 7 delivered, prepaid tha.",
    "F 210 pe customer ne aath sau ninety nine diye.",
    "G 55 ka parcel de diya, dedh hazaar cash mila.",
    "H 901 band hai, kal subah dobara jaana hai.",
    "J 18 done hai bhai.",
    "K 603 wale ne abhi cash nahi diya, dispatcher ko bata do.",
    "L 22 pe dedh sau mila, aur M 808 kal dopahar.",
]
CLIPS = {
    **{f"t1_{i:02d}": t for i, t in enumerate(T1_LINES, 1)},
    "haan": "Haan, sahi hai.",
    "t4_first": "Flat C 12 pe cash, saadhe chaar sau mila.",
    "t4_fix": "Nahi nahi, five sixty.",  # macOS Rishi says "saath" like "saat" (heard as 507)
}
FRAME = int(os.environ.get("DROPLOOP_FRAME", "512"))  # samples per chunk: 512 = 32 ms at 16 kHz, same as the browser worklet


def make_clips(folder: Path) -> dict:
    out = {}
    for name, text in CLIPS.items():
        p = folder / f"{name}.wav"
        if not p.exists():
            subprocess.run(["say", "-v", "Rishi", "-o", str(p), "--file-format=WAVE", "--data-format=LEI16@16000", text],
                           check=True)
        with wave.open(str(p)) as w:
            assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, p
            out[name] = w.readframes(w.getnframes())
    return out


class Rider:
    def __init__(self, ws):
        self.ws, self.events, self.audio_at, self.turn = ws, [], [], 0

    async def speak(self, pcm: bytes) -> float:
        await self.ws.send(json.dumps({"type": "start"}))
        t = time.perf_counter()
        for i in range(0, len(pcm), FRAME * 2):
            await self.ws.send(pcm[i:i + FRAME * 2])
            t += FRAME / 16000
            await asyncio.sleep(max(0, t - time.perf_counter()))
        await self.ws.send(json.dumps({"type": "stop"}))
        return time.perf_counter()

    async def until(self, pred, timeout=25.0):
        """Read messages until pred(msg) is true; binary audio is recorded as ('audio', t)."""
        end = time.perf_counter() + timeout
        while True:
            m = await asyncio.wait_for(self.ws.recv(), max(0.1, end - time.perf_counter()))
            now = time.perf_counter()
            if isinstance(m, bytes):
                ev = {"type": "audio", "t": now, "n": len(m)}
            else:
                ev = json.loads(m)
                ev["t"] = now
                if ev["type"] == "turn":
                    self.turn = ev["turn"]
            self.events.append(ev)
            if pred(ev):
                return ev


async def t1(base: str, clips: dict, n: int) -> list:
    rows = []
    for i in range(n):
        async with websockets.connect(base.replace("http", "ws") + "/ws/rider", max_size=None) as ws:
            r = Rider(ws)
            ready = await r.until(lambda e: e["type"] == "ready", 30)
            key = f"t1_{i % len(T1_LINES) + 1:02d}"
            t_end = await r.speak(clips[key])
            first = await r.until(lambda e: e["type"] == "audio")
            done = await r.until(lambda e: e["type"] == "turn_done", 30)
            srv = done.get("server") or {}
            e2fa = round((first["t"] - t_end) * 1000)
            await ws.send(json.dumps({"type": "hud", "turn": r.turn, "e2fa_ms": e2fa, "tool_ms": None}))
            await asyncio.sleep(0.3)
            rows.append({"i": i + 1, "clip": key, "model": ready["model"], "client_e2fa_ms": e2fa, "server_e2fa_ms": srv.get("e2fa_ms"),
                         "you": "".join(e["text"] for e in r.events if e["type"] == "you")})
            print(f"T1 {i + 1}: client {e2fa} ms, server {srv.get('e2fa_ms')} ms, heard={rows[-1]['you']!r}", flush=True)
        await asyncio.sleep(1)
    return rows


def nearest_rank(vals: list, q: float):
    """Nearest-rank percentile: the ceil(q*n)-th smallest value (the one method used for every number we publish)."""
    v = sorted(vals)
    return v[max(1, -(-int(q * 100) * len(v) // 100)) - 1] if v else None


async def t4(base: str, clips: dict) -> dict:
    async with websockets.connect(base.replace("http", "ws") + "/ws/rider", max_size=None) as ws:
        r = Rider(ws)
        ready = await r.until(lambda e: e["type"] == "ready", 30)
        await r.speak(clips["t4_first"])
        first = await r.until(lambda e: e["type"] == "audio")
        await asyncio.sleep(0.4)  # let the read-back play a little, then barge in
        t_press = time.perf_counter()
        speak = asyncio.create_task(r.speak(clips["t4_fix"]))
        intr = None
        try:
            intr = await r.until(lambda e: e["type"] == "interrupted", 8)
        except asyncio.TimeoutError:
            pass
        await speak
        await r.until(lambda e: e["type"] == "audio", 30)  # corrected read-back starts
        await r.until(lambda e: e["type"] == "turn_done", 30)  # ...and ends, then "haan"
        await asyncio.sleep(0.5)
        await r.speak(clips["haan"])
        try:
            await r.until(lambda e: e["type"] == "tool_result", 30)
            await r.until(lambda e: e["type"] == "turn_done", 30)
        except asyncio.TimeoutError:
            pass
        calls = [(e["name"], e["args"]) for e in r.events if e["type"] == "tool_result"]
    state = json.load(urllib.request.urlopen(base + "/api/state"))
    cash = next((o.get("cash_inr") for o in state["orders"] if o["order_id"] == "O-103"), None)
    amounts = [int(float(a.get("amount_inr", -1))) for n, a in calls if n == "post_cash"]
    res = {"model": ready["model"], "interrupted_ms_after_press": round((intr["t"] - t_press) * 1000) if intr else None,
           "first_readback_audio_ms": round((first["t"] - t_press) * 1000),
           "calls": calls, "cash_O103": cash,
           "agent": "".join(e["text"] for e in r.events if e["type"] == "agent"),
           "you": "".join(e["text"] for e in r.events if e["type"] == "you")}
    res["pass"] = bool(intr) and 560 in amounts and 450 not in amounts and cash == 560
    print(f"T4: {'PASS' if res['pass'] else 'FAIL'} interrupted+{res['interrupted_ms_after_press']} ms, "
          f"calls={calls}, cash O-103={cash}", flush=True)
    return res


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--clips", default="")
    ap.add_argument("--t1", type=int, default=5)
    ap.add_argument("--skip-t4", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        clips = make_clips(Path(a.clips) if a.clips else Path(tmp))
    out = {"t1": await t1(a.base, clips, a.t1) if a.t1 else []}
    vals = sorted(x["client_e2fa_ms"] for x in out["t1"])
    if vals:
        out["t1_method"] = "nearest-rank"
        out["t1_median_ms"], out["t1_p90_ms"] = nearest_rank(vals, 0.5), nearest_rank(vals, 0.9)
        print(f"T1 nearest-rank median {out['t1_median_ms']} ms, p90 {out['t1_p90_ms']} ms over {len(vals)} turns "
              f"(min {vals[0]}, max {vals[-1]})")
    if not a.skip_t4:
        out["t4"] = await t4(a.base, clips)
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
