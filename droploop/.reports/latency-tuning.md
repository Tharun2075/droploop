# T1 latency tuning (2026-11-29)

Yardstick: `tools/t1_t4_runner.py` (macOS `say` Rishi clip "Flat B 302 deliver ho gaya", 16 kHz PCM16, 32 ms chunks at
real-time pace, talk press/release = activityStart/activityEnd, manual VAD). E2FA = speech end (release) to first agent
audio byte. Server log and client agree within 3 ms, so the proxy adds nothing; all time is on the Gemini side.
Pass: median < 1500 ms over 20 turns, no dropped session. Free-tier key, no 429s seen.

## Stages (medians, ms after speech end)
- first server message (= first input transcript): 130-145 on 2.5 native audio, 215-250 on 3.x
- first output transcript: ~1070 (2.5, thinking off), ~755 (3.1 minimal)
- first audio byte: same as first output transcript on 3.x; on 2.5 audio lags the transcript by ~400-600 ms
Limiting stage: the model's time to its first spoken token (thinking + generation), not upload or VAD.

## One factor at a time
| run | model | thinking | chunk | turns | median | p90 | min |
|---|---|---|---|---|---|---|---|
| baseline (old report) | 2.5-flash-native-audio-latest | default | 32 ms | 20 | 2545 | - | 1759 |
| base_def | 2.5-flash-native-audio-latest | default | 32 ms | 8 | 2685 | 2963 | 1798 |
| base_off | 2.5-flash-native-audio-latest | budget 0 | 32 ms | 8 | 1700 | 2168 | 996 |
| m25p_off | 2.5-flash-native-audio-preview-12-2025 | budget 0 | 32 ms | 8 | 2285 | 3060 | 1150 |
| m31_def | 3.1-flash-live-preview | default | 32 ms | 8 | 972 | 1120 | 801 |
| m31_off | 3.1-flash-live-preview | level minimal | 32 ms | 8 | 786 | 1160 | 746 |
| m38_def | 3.8-live | default (refuses level and budget: APIError 1007) | 32 ms | 8 | 737 | 843 | 675 |
| t1_31_20 | 3.1-flash-live-preview | minimal | 32 ms | 20 | 755 | 906 | 696 |
| t1_38_20 | 3.8-live | default | 32 ms | 20 | 821 | 928 | 670 |
| c20_31 | 3.1-flash-live-preview | minimal | 20 ms | 8 | 766 | 815 | 712 |
| final (shipped defaults, no env) | 3.1-flash-live-preview | minimal | 32 ms | 20 (+T4) | 811 | 984 | 765 |

20 ms chunks: no gain, kept 32 ms (browser worklet unchanged). Shorter system prompt: not tried; the prompt is sent once
at connect, so it is not on the per-turn path, and first-message time (~220 ms) is already small.

## Quality gates on the candidates
- 3.1 minimal: T2 text harness 10/10; T4 PASS (interrupted +52 ms, only post_cash 560 written, O-103 = 560).
- 3.8-live: T2 9/10 (case 8 "H-901 pe teen sau bees rupaye mile": added an unrequested mark_delivered); T4 PASS.
- Final defaults run: T4 PASS (+54 ms), T7 PASS (20 turns, max |HUD - server| 2 ms).

## Hinglish read-back (3.1 minimal, agent's first reply in T2 cases 1-5, from voice-t2-tuned-3.1.json)
- "Flat A-101 deliver kar diya, sahi hai?"
- "Flat B-302 delivered, sahi hai?"
- "C-12 par paanch sau saath rupay cash mile. Sahi hai?"
- "Flat D-404 delivered, cash 2310 rupees. Sahi hai?"
- "Flat E-7 kal subah 10 baje reconfirm?"

## Chosen
`gemini-3.1-flash-live-preview` first, `thinking_level=minimal` (DROPLOOP_THINKING=off default), fallbacks 3.8-live then
2.5 native audio with thinking_budget=0. Caveat: 3.1 is a preview model; if it is withdrawn, 3.8-live is the fallback
(about the same speed, one T2 slip).
