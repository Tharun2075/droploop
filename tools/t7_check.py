"""T7: join server and client latency records from logs/latency.jsonl by (session_id, turn) and check the HUD
(client e2fa) is within +-100 ms of the server log, over the last N turns that have both.

Usage: python tools/t7_check.py [--log logs/latency.jsonl] [--n 20] [--tol 100]
"""
import argparse
import json
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="logs/latency.jsonl")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--tol", type=float, default=100)
    a = ap.parse_args()
    srv, cli = {}, {}
    for ln in open(a.log):
        r = json.loads(ln)
        k = (r.get("session_id"), r.get("turn"))
        if r.get("kind") == "server" and r.get("e2fa_ms") is not None:
            srv[k] = r
        elif r.get("kind") == "client" and r.get("e2fa_ms") is not None:
            cli[k] = r
    keys = [k for k in srv if k in cli][-a.n:]
    diffs = [cli[k]["e2fa_ms"] - srv[k]["e2fa_ms"] for k in keys]
    bad = [d for d in diffs if abs(d) > a.tol]
    print(f"T7: {len(keys)} joined turns, max |diff| {max(map(abs, diffs), default=0):.0f} ms, "
          f"{len(bad)} over {a.tol:.0f} ms -> {'PASS' if keys and len(keys) >= a.n and not bad else 'FAIL'}"
          + ("" if len(keys) >= a.n else f" (need {a.n} turns)"))
    return 0 if keys and len(keys) >= a.n and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
