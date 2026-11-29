"""DropLoop as an A2A server (agent card at /.well-known/agent-card.json).

    uv run --extra agent --extra a2a uvicorn deploy.a2a_app:app --port 8001

to_a2a builds the card from root_agent (name, description, sub-agent skills):
https://google.github.io/adk-docs/a2a/quickstart-exposing/
Gemini Enterprise registers the Agent Engine resource (register_gemini_enterprise.py);
this card is for other A2A clients. A2A_HOST/A2A_PORT set the URL put in the card.
The tools write records (verifier-gated), so every call except the card needs
`Authorization: Bearer $A2A_TOKEN`; with A2A_TOKEN unset all calls are refused.
uvicorn binds 127.0.0.1 by default; keep it that way unless A2A_TOKEN is set.
"""
from __future__ import annotations

import hmac
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from google.adk.a2a.utils.agent_to_a2a import to_a2a  # noqa: E402

from droploop.agent import root_agent  # noqa: E402

from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

CARD_PATHS = {"/.well-known/agent-card.json", "/.well-known/agent.json"}

app = to_a2a(root_agent, host=os.environ.get("A2A_HOST", "localhost"),
             port=int(os.environ.get("A2A_PORT", "8001")))


class RequireToken(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path in CARD_PATHS:
            return await call_next(request)
        token = os.environ.get("A2A_TOKEN", "")
        got = request.headers.get("authorization", "")
        if token and hmac.compare_digest(got, f"Bearer {token}"):
            return await call_next(request)
        return JSONResponse({"error": "A2A_TOKEN bearer required"}, status_code=401)


app.add_middleware(RequireToken)
