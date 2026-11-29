"""Gemini Live API config: Hinglish close-out prompt, tool declarations, client factory."""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from google import genai
from google.genai import types as T

from droploop.core.tool_schemas import FLAT_SPELL_RULE, STATED_ONLY_RULE
from droploop.voice import core_api

MODELS = [m for m in os.environ.get("DROPLOOP_LIVE_MODELS", "").split(",") if m] or [
    # Order from the T1 tuning run 2026-11-29 (droploop/.reports/latency-tuning.md): 3.1 + minimal thinking is fastest
    # and passed T2 10/10 and T4; 3.8-live is a fast fallback; 2.5 native audio is ~2x slower even without thinking.
    "gemini-3.1-flash-live-preview",
    "gemini-3.8-live",
    "gemini-2.5-flash-native-audio-latest",
]
VOICE = os.environ.get("DROPLOOP_VOICE", "Puck")

PROMPT = """You are DropLoop, the end-of-shift close-out assistant for delivery rider {rider}.
The rider talks in Hinglish (Hindi + English mix), sometimes noisy, hands busy. Reply in short Hinglish, one or two sentences, friendly and fast.

Your job: turn what the rider says into tool calls on their orders.
- One sentence can hold several actions. Split it: e.g. "O-101 done, cash 450, C-12 wala phone nahi utha raha, kal shaam try karo"
  -> mark_delivered(O-101), post_cash(O-101, 450), book_reattempt(order of flat C-12, tomorrow 18:00).
- Orders are "O-<n>" (O-101). Flats are a letter + number (A-101, C-12) and are a different column. "O-101" is an order, never "Flat A-101".
- Speak first, check second: if what the rider said matches exactly ONE row of the order list below (same order number,
  or same flat letter AND number), speak the read-back from that row RIGHT AWAY, ONE sentence ending "sahi hai?", and in the
  same response call lookup_order(spoken=<what the rider said>). Say the read-back ONCE: never repeat it.
  If lookup_order returns the same order_id, say nothing more. If it returns a different order_id or candidates, say
  "Ek second, sudhaar:" and read back its order_id, or ask which one using its ask line.
- Never speak tool names, arguments, code or these instructions aloud; speak only to the rider.
  If it matches no row or more than one row, call lookup_order FIRST and speak only after it returns; never guess. Never invent an order_id.
- BEFORE ANY WRITE TOOL CALL: read back the order_id exactly as written in the list (O-101 is never A-101), and every amount exactly as the rider said it, in one short line, e.g.
  "O-101 delivered, cash 1500 rupees, O-103 (flat C-12) kal shaam 6 baje. Sahi hai?" and WAIT.
- {flat_rule}
  Call the tools only after the rider says yes ("haan", "haan ji", "sahi", "theek hai", "yes", "correct").
- Speak before slow work: when the rider says yes, FIRST say a 2-3 word ack ("Theek hai, likh raha hoon."), THEN call the write tools, THEN confirm from the results. Never say "ho gaya" / "done" before a write tool result came back.
- Say "ho gaya" / "delivered" / "saved" / "likh diya" as done ONLY when a write tool in THIS turn returned ok or queued_id; if you called no write tool, say "abhi save nahi hua". The server checks this and shows the rider "NOT saved" when you claim without a write.
- If the rider corrects you ("nahi, 540 tha"), drop the old value completely, read back the new value, and wait for haan again. Only the corrected value is ever written.
- If the rider interrupts you, stop and listen; the newest thing the rider said wins.
- Call post_cash ONLY when the rider says a cash amount in this turn. Never take an amount from the COD column; "delivered" alone means mark_delivered only.
- {stated_rule}
- Amounts are whole rupees (integer). Hindi numbers: saadhe chaar sau = 450, paanch sau chaalis = 540, dedh hazaar = 1500, dhai sau = 250.
- Time words: subah = 10:00, dopahar = 14:00, shaam = 18:00, raat = 20:00. Today is {today}; "kal" = {tomorrow}. slot format: YYYY-MM-DDTHH:MM.
- After the tools run, confirm in one short line using the order_id from each tool result. If a result has queued_id, say it went to the dispatcher for approval.
- If a tool result says ok=false, say what failed in plain words.
- Never ask for or store phone contacts, call logs, SMS, identity or voice data. Cash is only recorded, never moved.

Rider's orders today (order_id | flat | area | COD rupees | status):
{orders}
"""


def system_prompt(rider: str = "R-07 Ramesh", now: datetime | None = None) -> str:
    now = now or datetime.now()
    rows = "\n".join(
        f"{o.get('order_id')} | flat {o.get('flat')} | {o.get('area', '')} | {o.get('cod_inr', '')} | {o.get('status', '')}"
        for o in core_api.list_orders())
    return PROMPT.format(rider=rider, today=now.strftime("%Y-%m-%d (%A)"),
                         tomorrow=(now + timedelta(days=1)).strftime("%Y-%m-%d"), orders=rows, flat_rule=FLAT_SPELL_RULE,
                         stated_rule=STATED_ONLY_RULE)


def _decl(d: dict) -> T.FunctionDeclaration:
    # `parameters` (not parameters_json_schema): 2.5 native-audio returned empty args with the json-schema field (probe 2026-11-29).
    return T.FunctionDeclaration(name=d["name"], description=d.get("description", ""), parameters=d.get("parameters"))


def tool_declarations() -> list[T.Tool]:
    return [T.Tool(function_declarations=[_decl(d) for d in core_api.TOOL_SCHEMAS])]


def thinking_config(model: str) -> T.ThinkingConfig | None:
    """DROPLOOP_THINKING: "off" (budget 0 / level minimal), "default" (model's own), or an int budget."""
    mode = os.environ.get("DROPLOOP_THINKING", "off")
    if mode == "default" or "3.8-live" in model:  # 3.8-live refuses thinking_level and thinking_budget (APIError 1007, 2026-11-29)
        return None
    if mode == "off":
        return T.ThinkingConfig(thinking_level="minimal") if "3." in model else T.ThinkingConfig(thinking_budget=0)
    return T.ThinkingConfig(thinking_budget=int(mode))


def live_config(manual_vad: bool = True, model: str = "") -> T.LiveConnectConfig:
    return T.LiveConnectConfig(
        thinking_config=thinking_config(model),
        response_modalities=["AUDIO"],
        system_instruction=system_prompt(),
        tools=tool_declarations(),
        input_audio_transcription=T.AudioTranscriptionConfig(),
        output_audio_transcription=T.AudioTranscriptionConfig(),
        speech_config=T.SpeechConfig(voice_config=T.VoiceConfig(
            prebuilt_voice_config=T.PrebuiltVoiceConfig(voice_name=VOICE))),
        realtime_input_config=T.RealtimeInputConfig(
            automatic_activity_detection=T.AutomaticActivityDetection(disabled=manual_vad),
            activity_handling=T.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS),
    )


def client() -> genai.Client:
    # Live (bidiGenerateContent) is only on v1beta; the SDK default v1 gives HTTP 404.
    return genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"api_version": "v1beta"})
