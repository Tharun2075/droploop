"""Live letter-flat check: run tests/voice/cases.letter_cases()[0] against a running server and print what the agent says.

Usage: python tools/letter_live.py [--url ws://127.0.0.1:8080/ws/rider] [--idx 1]
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.voice.cases import letter_cases  # noqa: E402
from tools.text_harness import run_case  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8080/ws/rider")
    ap.add_argument("--idx", type=int, default=1)
    a = ap.parse_args()
    case = letter_cases()[a.idx - 1]
    r = await run_case(a.url, case)
    print("USER :", case["say"])
    print("WANT readback:", case["readback"])
    for i, t in enumerate(r["agent"], 1):
        print(f"AGENT turn {i}: {t}")
    print("TOOLS:", r["got"])
    print("error:", r["error"], "| tool-pass:", r["pass"])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
