"""One rider WebSocket <-> one Gemini Live session.

Browser -> server: binary = PCM16 mono 16 kHz mic audio (only while the talk button is held);
  JSON {"type": "start"} talk pressed (barge-in), {"type": "stop"} talk released (speech end),
  {"type": "text", "text": ...} typed turn, {"type": "hud", "turn", "e2fa_ms", "tool_ms"} client-side timings.
Server -> browser: binary = PCM16 mono 24 kHz agent audio; JSON events (ready, turn, you, agent,
  tool_call, tool_result, tool_cancelled, interrupted, turn_done, notice, error).
Audio is relayed in memory only and never written anywhere.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types as T

from droploop.voice import claim_guard, core_api, latency, live
from droploop.voice.hub import hub

log = logging.getLogger("droploop.voice")
MAX_SESSION_S = int(os.environ.get("DROPLOOP_MAX_SESSION_S", "600"))


class RiderSession:
    def __init__(self, ws: WebSocket, actor: str = "R-07"):
        self.ws, self.actor = ws, actor
        self.session_id = "S-" + uuid.uuid4().hex[:8]
        self.turn: latency.Turn | None = None
        self.turn_n = 0
        self.logged = True
        self.talking = False
        self.model = ""
        self.calls: dict[str, dict] = {}  # Live call id -> core result (write_id / queued_id)
        self.said = ""  # agent output transcript of the current turn (memory only, never logged)
        self.ok_calls: dict[str, tuple[int, str]] = {}  # call id -> (turn, ORDER-ID) of each write that succeeded

    async def send(self, obj: dict) -> None:
        await self.ws.send_text(json.dumps(obj))

    def _new_turn(self, source: str) -> None:
        self._finish_turn()
        self.turn_n += 1
        self.turn = latency.Turn(self.session_id, self.turn_n, self.model, source)
        self.logged = False
        self.said = ""

    def _finish_turn(self) -> dict | None:
        if self.turn is None or self.logged:
            return None
        self.logged = True
        rec = self.turn.record()
        latency.write(rec)
        return rec

    async def run(self) -> None:
        await self.ws.accept()
        last_err = None
        for model in live.MODELS:
            try:
                async with live.client().aio.live.connect(model=model, config=live.live_config(model=model)) as s:
                    self.model = model
                    await self.send({"type": "ready", "session_id": self.session_id, "model": model,
                                     "stub": core_api.USING_STUB, "max_session_s": MAX_SESSION_S})
                    await self._pump(s)
                    return
            except WebSocketDisconnect:
                return
            except Exception as e:  # connect failure -> next model; 429 included, never retried in a loop
                last_err = e
                log.warning("live connect failed on %s: %s", model, type(e).__name__)
                if self.model:  # failed mid-session, not at connect
                    break
        try:
            await self.send({"type": "error", "text": f"Live session failed: {type(last_err).__name__}: {str(last_err)[:200]}"})
            await self.ws.close()
        except Exception:
            pass

    async def _pump(self, s) -> None:
        up = asyncio.create_task(self._upstream(s))
        down = asyncio.create_task(self._downstream(s))
        done, pending = await asyncio.wait({up, down}, timeout=MAX_SESSION_S, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        self._finish_turn()
        for t in done:
            if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
                raise t.exception()

    async def _upstream(self, s) -> None:
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("bytes") is not None:
                if self.talking:
                    await s.send_realtime_input(audio=T.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000"))
                continue
            data = json.loads(msg.get("text") or "{}")
            kind = data.get("type")
            if kind == "start":
                if self.turn is not None and not self.logged:
                    self.turn.interrupted = True
                self.talking = True
                await s.send_realtime_input(activity_start=T.ActivityStart())
            elif kind == "stop":
                self.talking = False
                await s.send_realtime_input(activity_end=T.ActivityEnd())
                self._new_turn("voice")
                await self.send({"type": "turn", "turn": self.turn_n})
            elif kind == "text" and data.get("text"):
                self._new_turn("text")
                await self.send({"type": "turn", "turn": self.turn_n})
                await s.send_client_content(turns=T.Content(role="user", parts=[T.Part(text=data["text"])]),
                                            turn_complete=True)
            elif kind == "hud":
                latency.write({"kind": "client", "session_id": self.session_id, "turn": data.get("turn"),
                               "e2fa_ms": data.get("e2fa_ms"), "tool_ms": data.get("tool_ms")})

    async def _downstream(self, s) -> None:
        while True:
            async for m in s.receive():
                await self._handle(s, m)

    async def _handle(self, s, m) -> None:
        sc = m.server_content
        if self.turn:
            self.turn.mark("first_msg")
        if sc is not None:
            if sc.interrupted:
                if self.turn:
                    self.turn.interrupted = True
                await self.send({"type": "interrupted"})
            if sc.input_transcription and sc.input_transcription.text:
                if self.turn:
                    self.turn.mark("in_tx")
                await self.send({"type": "you", "text": sc.input_transcription.text})
            if sc.output_transcription and sc.output_transcription.text:
                if self.turn:
                    self.turn.mark("out_tx")
                self.said += sc.output_transcription.text
                await self.send({"type": "agent", "text": sc.output_transcription.text})
            if sc.model_turn and sc.model_turn.parts:
                for p in sc.model_turn.parts:
                    if p.inline_data and p.inline_data.data:
                        if self.turn and self.turn.first_audio():
                            await self.send({"type": "first_audio", "turn": self.turn_n})
                        await self.ws.send_bytes(p.inline_data.data)
            if sc.turn_complete:
                await self._guard_claim()
                rec = self._finish_turn()
                await self.send({"type": "turn_done", "turn": self.turn_n, "server": rec})
        if m.tool_call and m.tool_call.function_calls:
            responses, changed = [], []
            for fc in m.tool_call.function_calls:
                if self.turn and self.turn.t_first_tool is None:
                    self.turn.t_first_tool = latency.now_ms()
                args = dict(fc.args or {})
                await self.send({"type": "tool_call", "id": fc.id, "name": fc.name, "args": args})
                t0 = time.perf_counter()
                result = await asyncio.to_thread(core_api.call_tool, fc.name, args, self.actor, self.session_id)
                ms = round((time.perf_counter() - t0) * 1000, 1)
                if self.turn:
                    self.turn.tools.append({"name": fc.name, "ms": ms})
                await self.send({"type": "tool_result", "id": fc.id, "name": fc.name, "args": args, "result": result, "ms": ms})
                if fc.id:
                    self.calls[fc.id] = result
                if claim_guard.write_ok(fc.name, result, core_api.READ_TOOLS):
                    self.ok_calls[fc.id or f"turn{self.turn_n}-{len(self.ok_calls)}"] = (
                        self.turn_n, str(args.get("order_id", "")).upper())
                responses.append(T.FunctionResponse(id=fc.id, name=fc.name, response=result))
                if fc.name not in core_api.READ_TOOLS:
                    changed.append({"tool": fc.name, "args": args, "result": result, "session_id": self.session_id})
            await s.send_tool_response(function_responses=responses)
            for c in changed:  # dispatcher broadcast after the model has its answer: off the audio path
                await hub.changed(c)
        if m.tool_call_cancellation and m.tool_call_cancellation.ids:
            await self.cancel_calls(m.tool_call_cancellation.ids)
        if m.go_away:
            await self.send({"type": "notice", "text": "Session ending soon; tap talk again to reconnect."})

    async def _guard_claim(self) -> None:
        """The voice said a write is done but no write tool succeeded this turn: tell the rider it is not saved."""
        if self.turn is None or self.logged:
            return
        wrote = any(t == self.turn_n for t, _ in self.ok_calls.values())
        written = {o for t, o in self.ok_calls.values() if t != self.turn_n and o}
        if claim_guard.unsaved_claim(self.said, wrote, written):
            self.turn.unsaved_claim = True
            log.warning("unsaved claim: session=%s turn=%s (voice said done, no write tool succeeded)",
                        self.session_id, self.turn_n)
            await self.send({"type": "unsaved_claim", "turn": self.turn_n, "text": claim_guard.NOT_SAVED})

    async def cancel_calls(self, ids) -> None:
        """Barge-in after a tool call: the model cancelled these call ids, so
        take their effect back. A queued item is rejected (nothing was written);
        a direct write is undone through the core undo (never a blind restore)."""
        for cid in ids:
            res = self.calls.pop(cid, None)
            self.ok_calls.pop(cid, None)  # undone / rejected: no longer counts as saved for the claim guard
            if not res:
                continue
            if res.get("queued_id") and not res.get("write_id"):
                out = await asyncio.to_thread(core_api.queue.reject, res["queued_id"], "voice-cancel")
                what = {"queued_id": res["queued_id"]}
            elif res.get("write_id"):
                out = await asyncio.to_thread(core_api.undo.undo, res["write_id"], self.actor, self.session_id)
                what = {"write_id": res["write_id"]}
            else:
                continue
            await self.send({"type": "tool_cancelled", "id": cid, **what, "result": out})
            await hub.changed({"cancelled": cid, **what, "result": out, "session_id": self.session_id})
