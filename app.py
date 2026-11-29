"""DropLoop web entry: rider voice page, dispatcher console, Live API proxy.

Run: GEMINI_API_KEY=... uvicorn app:app --port 8080
The API key stays on the server; the browser only talks to /ws/rider.
"""
from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path

from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from droploop.voice import core_api
from droploop.voice.hub import cached_snapshot, hub
from droploop.voice.session import RiderSession

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
WEB = Path(__file__).parent / "web"
DISPATCHER = os.environ.get("DROPLOOP_DISPATCHER", "dispatcher")

app = FastAPI(title="DropLoop")
app.mount("/static", StaticFiles(directory=WEB), name="static")


def same_origin(headers) -> bool:
    """A browser must come from this page's own origin (blocks WebSocket
    hijacking and cross-site POSTs). Non-browser clients send no Origin; on
    Cloud Run (K_SERVICE set) a missing Origin is refused too.
    Origin is forgeable by curl: it only stops browsers, not scripts."""
    origin = headers.get("origin")
    if origin is None:
        return not os.environ.get("K_SERVICE")
    return urlparse(origin).netloc == headers.get("host")


def token_ok(supplied: str | None) -> bool:
    """When DROPLOOP_DISPATCH_TOKEN is set, dispatcher calls must carry it
    (X-Dispatch-Token header, or ?token= on the socket), whatever the Origin.
    Unset = local demo, no token needed."""
    token = os.environ.get("DROPLOOP_DISPATCH_TOKEN")
    if not token:
        return True
    return hmac.compare_digest((supplied or "").encode(), token.encode())


def post_allowed(headers) -> bool:
    """POST routes change data. With a token set: the token decides (Origin
    is forgeable). Without one: the page's own origin only, no missing Origin."""
    if os.environ.get("DROPLOOP_DISPATCH_TOKEN"):
        return token_ok(headers.get("x-dispatch-token"))
    origin = headers.get("origin")
    return origin is not None and urlparse(origin).netloc == headers.get("host")


@app.get("/")
def rider_page():
    return FileResponse(WEB / "rider.html")


@app.get("/dispatch")
def dispatch_page():
    return FileResponse(WEB / "dispatch.html")


# Cloud Run's front end answers /healthz itself (404), so /health is the live path
@app.get("/health")
@app.get("/healthz")
def healthz():
    return {"ok": True, "key": bool(os.environ.get("GEMINI_API_KEY")), "core_stub": core_api.USING_STUB,
            "dispatch_token": bool(os.environ.get("DROPLOOP_DISPATCH_TOKEN"))}


@app.get("/api/state")
def state():
    return cached_snapshot()


@app.post("/api/queue/{item_id}/{verb}")
async def queue_action(item_id: str, verb: str, request: Request):
    if not post_allowed(request.headers):
        raise HTTPException(403, "cross-origin")
    if verb not in ("approve", "reject"):
        raise HTTPException(404)
    if core_api.get_store().get(f"{core_api.QUEUE}/{item_id}") is None:
        raise HTTPException(404, "unknown queue item")
    try:
        result = getattr(core_api.queue, verb)(item_id, DISPATCHER)
    except KeyError:
        raise HTTPException(404, "unknown queue item")
    await hub.changed({"queue": verb, "item_id": item_id, "result": result})
    return result


@app.post("/api/undo/{write_id}")
async def undo_write(write_id: str, request: Request):
    if not post_allowed(request.headers):
        raise HTTPException(403, "cross-origin")
    if core_api.get_store().get(f"{core_api.WRITES}/{write_id}") is None:
        raise HTTPException(404, "unknown write")
    result = core_api.undo.undo(write_id, DISPATCHER)
    await hub.changed({"undo": write_id, "result": result})
    return result


@app.websocket("/ws/rider")
async def ws_rider(ws: WebSocket):
    if not same_origin(ws.headers):
        await ws.close(code=1008)
        return
    await RiderSession(ws).run()


@app.websocket("/ws/dispatch")
async def ws_dispatch(ws: WebSocket):
    if not same_origin(ws.headers) or not token_ok(ws.query_params.get("token")):
        await ws.close(code=1008)
        return
    await ws.accept()
    await hub.join(ws)
    try:
        while True:
            await ws.receive_text()  # keepalive pings only
    except WebSocketDisconnect:
        hub.leave(ws)
