"""Live (native audio) path for the DropLoop close-out agent.

Same agents, same tools, same verifier gate; only the model changes to a Gemini Live
model and the runner uses Runner.run_live. Push-to-talk: the caller sends one PCM16
16 kHz mono clip per press (no always-on mic, no voiceprints).

Status: the code path builds offline; a full audio round-trip was not tested.

    python -m droploop.agent.live --text "A-101 de diya, 1240 cash"   # text over Live
"""
from __future__ import annotations

import argparse
import asyncio

from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import InMemoryRunner
from google.genai import types

from . import agent as A

APP = "droploop_live"


def live_agent(model: str = A.LIVE_MODEL):
    """Copy of root_agent (and its verifier sub-agent) on a Live model."""
    verifier = A.verifier_agent.model_copy(update={"model": A._model(model), "parent_agent": None})
    root = A.root_agent.model_copy(update={"model": A._model(model), "sub_agents": [verifier]})
    verifier.parent_agent = root
    return root


def run_config(audio_out: bool = True) -> RunConfig:
    return RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=["AUDIO"] if audio_out else ["TEXT"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )


async def close_out(clips: list[bytes] | None = None, text: str | None = None,
                    model: str = A.LIVE_MODEL, max_events: int = 200) -> list[str]:
    """Send one push-to-talk clip (or text) per turn; return transcripts and tool events."""
    runner = InMemoryRunner(agent=live_agent(model), app_name=APP)
    session = await runner.session_service.create_session(app_name=APP, user_id="R-07")
    q = LiveRequestQueue()
    if text:
        q.send_content(types.Content(role="user", parts=[types.Part(text=text)]))
    for clip in clips or []:
        q.send_realtime(types.Blob(data=clip, mime_type="audio/pcm;rate=16000"))
    out: list[str] = []
    n = 0
    async for ev in runner.run_live(session=session, live_request_queue=q, run_config=run_config()):
        n += 1
        for fc in ev.get_function_calls():
            out.append(f"call {fc.name} {dict(fc.args or {})}")
        tr = ev.output_transcription
        if tr and tr.text and not ev.partial:
            out.append(f"agent: {tr.text}")
        if ev.turn_complete or n >= max_events:
            break
    q.close()
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--text", required=True)
    p.add_argument("--model", default=A.LIVE_MODEL)
    a = p.parse_args()
    for line in asyncio.run(close_out(text=a.text, model=a.model)):
        print(line)


if __name__ == "__main__":
    main()
