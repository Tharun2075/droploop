"""Probe which Live models answer on this key (text in, audio out, one tool)."""
import asyncio, os, sys, time
from google import genai
from google.genai import types as T

MODELS = sys.argv[1:] or ["gemini-2.5-flash-native-audio-latest",
    "gemini-2.5-flash-native-audio-preview-12-2025", "gemini-3.1-flash-live-preview"]
TOOL = T.Tool(function_declarations=[T.FunctionDeclaration(
    name="mark_delivered", description="Mark an order delivered. Call only after the rider said haan.",
    parameters={"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]})])

async def probe(model):
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"api_version": "v1beta"})
    cfg = T.LiveConnectConfig(response_modalities=["AUDIO"], tools=[TOOL],
        system_instruction="You are a terse delivery assistant. If asked to mark an order delivered, call mark_delivered immediately.",
        output_audio_transcription=T.AudioTranscriptionConfig())
    t0 = time.monotonic(); first = None; calls = []; text = ""
    try:
        async with client.aio.live.connect(model=model, config=cfg) as s:
            await s.send_realtime_input(text="Order O-302 delivered, mark it now please.")
            async for m in s.receive():
                if m.server_content and m.server_content.model_turn and first is None:
                    first = time.monotonic() - t0
                if m.server_content and m.server_content.output_transcription:
                    text += m.server_content.output_transcription.text or ""
                if m.tool_call:
                    calls += [(f.name, dict(f.args or {})) for f in m.tool_call.function_calls]
                    await s.send_tool_response(function_responses=[T.FunctionResponse(id=f.id, name=f.name, response={"ok": True}) for f in m.tool_call.function_calls])
                if m.server_content and m.server_content.turn_complete and (calls or time.monotonic()-t0 > 20):
                    break
                if time.monotonic() - t0 > 25: break
        print(f"{model}: OK first_audio={first and round(first,2)}s calls={calls} said={text[:80]!r}")
    except Exception as e:
        print(f"{model}: FAIL {type(e).__name__}: {str(e)[:160]}")

async def main():
    for m in MODELS: await probe(m)
asyncio.run(main())
