"""T2 starter: send scripted Hinglish text turns to a running DropLoop server (/ws/rider), auto-confirm with "haan",
and check the tool calls + args. One fresh Live session per utterance.

Usage: python tools/text_harness.py [--url ws://127.0.0.1:8080/ws/rider] [--out report.json] [--only 1,4]
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.voice.cases import cases, score  # noqa: E402

CONFIRM = "haan, sahi hai"


async def run_case(url: str, case: dict, max_turns: int = 4, turn_timeout: float = 25.0) -> dict:
    got, agent_text, turns, err = [], [], 0, None
    t0 = time.perf_counter()
    async with websockets.connect(url, max_size=None) as ws:
        ready = json.loads(await asyncio.wait_for(ws.recv(), 30))
        if ready.get("type") != "ready":
            return {"say": case["say"], "error": ready, "pass": False}
        model = ready.get("model")
        text = case["say"]
        while turns < max_turns:
            turns += 1
            await ws.send(json.dumps({"type": "text", "text": text}))
            called = False
            said = []
            try:
                while True:
                    m = await asyncio.wait_for(ws.recv(), turn_timeout)
                    if isinstance(m, bytes):
                        continue
                    m = json.loads(m)
                    if m["type"] == "tool_result":
                        got.append((m["name"], m["args"]))
                        called = True
                    elif m["type"] == "agent":
                        said.append(m["text"])
                    elif m["type"] == "turn_done":
                        # after tool calls the model often speaks again before its final turn_complete
                        if called:
                            try:
                                while True:
                                    m2 = await asyncio.wait_for(ws.recv(), 4)
                                    if isinstance(m2, bytes):
                                        continue
                                    m2 = json.loads(m2)
                                    if m2["type"] == "tool_result":
                                        got.append((m2["name"], m2["args"]))
                                    elif m2["type"] == "agent":
                                        said.append(m2["text"])
                            except asyncio.TimeoutError:
                                pass
                        break
                    elif m["type"] == "error":
                        err = m["text"]
                        break
            except asyncio.TimeoutError:
                err = f"turn {turns} timed out"
            agent_text.append("".join(said).strip())
            if err or called:
                break
            text = CONFIRM
    ok, missing, extra = score(case["want"], got)
    return {"say": case["say"], "model": model, "turns": turns, "got": got, "missing": missing, "extra": extra,
            "agent": agent_text, "error": err, "pass": ok and not err, "secs": round(time.perf_counter() - t0, 1)}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8080/ws/rider")
    ap.add_argument("--out", default="")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    cs = cases()
    idx = [int(x) for x in a.only.split(",")] if a.only else list(range(1, len(cs) + 1))
    results = []
    for i in idx:
        r = await run_case(a.url, cs[i - 1])
        r["case"] = i
        results.append(r)
        print(f"case {i:2d} {'PASS' if r['pass'] else 'FAIL'} turns={r.get('turns')} {r.get('secs')}s got={r.get('got')}"
              + (f" missing={r['missing']}" if r.get("missing") else "") + (f" err={r['error']}" if r.get("error") else ""),
              flush=True)
        await asyncio.sleep(1.0)  # stay gentle on free-tier quota
    n = sum(r["pass"] for r in results)
    print(f"T2-starter: {n}/{len(results)} pass")
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=1, ensure_ascii=False))
    return 0 if n == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
