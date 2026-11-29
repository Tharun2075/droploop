# DropLoop

**Try it live:** [rider page](https://droploop-puywhdzfzq-el.a.run.app) · [dispatcher console](https://droploop-puywhdzfzq-el.a.run.app/dispatch) (synthetic demo orders O-101..O-112, reseeded daily)

A voice close-out agent for delivery riders, built for **Build with Gemini**. The rider holds a button and says one
Hinglish sentence: "Flat C-12 done, cash 560, next wala customer phone nahi utha raha, kal shaam try karo."
DropLoop (Gemini Live API, native audio, function calling) turns it into real writes: `mark_delivered`, `post_cash`,
`book_reattempt` (and `cancel_order`). It reads every flat and amount back, waits for "haan", and only then writes.
Risky actions wait in a dispatcher approval queue, and every write can be undone without wiping newer edits.

| Rider page | Dispatcher approval queue | Undo and conflict |
|---|---|---|
| <img src="docs/img/rider-crop.png" width="180"> | <img src="docs/img/dispatch-approval.png" width="380"> | <img src="docs/img/dispatch-undo.png" width="380"> |

Screenshots come from a local run on synthetic seed data (1 rider, 12 orders), without a live Gemini call.

## Measured numbers

| Claim | Value | Source file |
|---|---|---|
| Speech end to first agent audio (T1) | median 825 ms, p90 856 ms (nearest rank), 10 spoken Hinglish clips, `gemini-3.1-flash-live-preview` | `droploop/.reports/voice-t1t4.json` |
| Barge-in (T4) | 10/10 runs, playback cut 55-62 ms after the rider starts talking, cash posted once; `gemini-3.8-live` | `droploop/.reports/voice-t1t4.json`, `droploop/.reports/voice-t4.json` |
| Noise test | 60 clips: 96.7% of amounts right at 5 dB SNR, 90.0% at 0 dB; the read-back exposed 4 of 4 misheard amounts | `docs/noise-RESULTS.md`, `docs/noise-SOURCES.md` |
| Offline tests | 143 passed | `uv run --extra agent --extra a2a --extra firestore pytest -q` |
| ADK eval set | 12 cases, all scored on Vertex AI (gemini-3-flash-preview): 12/12 passed, thresholds unchanged; each case runs on its own seeded store (`DROPLOOP_STORE_PER_SESSION=1`) | `.reports/adk-eval.txt` (before the cash-only fix, 11/12: `.reports/adk-eval-2026-11-29-before-cashfix.txt`) |

Caveats: the noise test used one synthetic voice (macOS `say`) over real traffic noise, scored with a flash-lite model
through `generateContent`, not the Live API. T1 and T4 used different Live models. Thinking budget was the main latency
cost; see `droploop/.reports/latency-tuning.md`.

## Quick start

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

**1. Offline demo mode (no key).** The app starts without a key. The dispatcher console, approval queue, undo and the
core tools work; the rider's voice does not.

```bash
uv sync
uv run uvicorn app:app --port 8000
```

- Dispatcher console: http://127.0.0.1:8000/dispatch
- Health check: http://127.0.0.1:8000/health

**2. With a free Gemini key (voice).** Get a free key from Google AI Studio and keep it in your environment, never in the repo.

```bash
export GEMINI_API_KEY=...
uv run uvicorn app:app --port 8000
```

Rider page: http://127.0.0.1:8000/ . Hold the button to talk; audio is sent only while the button is red and the badge
says "Sending audio". The free tier has small per-model daily quotas; `DROPLOOP_LIVE_MODELS` and `DROPLOOP_THINKING=off|default|<budget>` override the defaults.

## Architecture

![DropLoop architecture](docs/img/architecture.png)

The rider's browser streams 16 kHz PCM to a FastAPI WebSocket proxy that holds the API key and routes tool calls.
Every tool call goes through the core verifier, then Firestore transactions. In the cloud, Cloud Run and the Agent Engine agent share one Firestore store, so the
verifier sees every queued item; an in-memory store is used locally.
Code: `droploop/core` (tools, verifier, queue, undo, store), `droploop/voice` (Live session), `web/` (rider and dispatcher pages).

## ADK agent

`droploop/agent/agent.py` is a Google ADK agent: root `LlmAgent` `droploop_closeout` with the same four typed tools, and a
sub-agent `droploop_verifier` that explains to the rider, in Hinglish, why an action is waiting. A `before_tool_callback`
(`verifier_gate`) runs the core verifier before every write. Models come from `DROPLOOP_ADK_MODEL` (a list); a 429
moves to the next model through `FallbackModel`. The web path uses `google.genai` directly with the same core verifier;
the ADK agent is a separate path. See `docs/GEMINI-ENTERPRISE.md`.

```bash
uv sync --extra agent
GOOGLE_API_KEY=... uv run adk run droploop/agent
```

## Safety design

- **Read-back.** Every flat id and amount is spoken back; nothing is written until the rider says "haan". The rider can cut in ("nahi, 650 tha") and the agent stops and corrects itself.
- **Verifier.** Rule gate inside every write: cash more than 100 rupees off the expected COD, a re-attempt past the SLA, a cancel of a delivered or paid order, `post_cash` after the day sheet is closed.
- **Approval.** A risky action goes to the dispatcher queue and nothing is written until a human approves.
- **CAS undo.** Undo is compare-and-set on the record version: restore only if the record is unchanged; a newer edit opens a conflict item for a human instead of a blind restore.
- **Privacy (DPDP Act 2023).** Audio is streamed to Gemini for the live turn only; no audio is stored and there are no voiceprints. Only confirmed order updates and transcript text are saved. Synthetic orders only; no access to contacts, call logs or SMS.

## Tests

```bash
uv sync --extra agent --extra a2a   # the agent and deploy tests import google-adk and a2a
uv run pytest -q                    # 142 offline tests (core, voice, agent, deploy), no key needed
uv run python tools/text_harness.py --url ws://127.0.0.1:8000/ws/rider                    # T2, live model, text mode
uv run python tools/t1_t4_runner.py --base http://127.0.0.1:8000 --t1 20 --out t1t4.json   # T1 latency, T4 barge-in
uv run python tools/t7_check.py                                                            # T7: HUD vs server latency log
```

## Deploy

`deploy/` holds the scripts we used: `cloud_run.sh` (web app and live voice proxy), `agent_engine.py` (ADK agent on
Vertex AI Agent Engine), `register_gemini_enterprise.py` (adds the agent to a Gemini Enterprise app) and `a2a_app.py`
(A2A agent card). Every script has a `--dry-run`; steps, costs and pitfalls are in `deploy/README.md` and `deploy/PITFALLS.md`.

## Honest status

- Live on Cloud Run in `asia-south1` (rider page and dispatcher console), deployed with `deploy/cloud_run.sh`;
  state lives in Firestore (`asia-south1`), shared with the Agent Engine agent.
- The ADK agent runs on Vertex AI Agent Engine and is registered as an agent in a Gemini Enterprise app (30-day trial licence).
- ADK eval: 12 of 12 cases pass on Vertex AI. "O-101 ka cash 1500 liya" now records cash only and asks "delivered bhi hua?" instead of marking the order delivered.
- No rider login yet; the dispatcher console is behind a shared token. Enough for the demo, not for production.
- Gemini Live API calls from the rider page are not pinned to India.
- Synthetic orders only (1 rider, 12 orders).

## Licence

Apache-2.0, Copyright 2026 DropLoop team. See `LICENSE`.
