"""Offline checks for the ADK agent: builds, tools map 1:1 to core, verifier gate queues."""
import inspect
from types import SimpleNamespace

import pytest

from droploop.agent import agent as A
from droploop.agent import live
from droploop.core import queue, tool_schemas, tools as core_tools
from droploop.core.store import reset_store


class FakeCtx:
    """Just enough of ToolContext for the tools and the gate (no network, no runner)."""

    def __init__(self, sid="sess-test"):
        self.state = {}
        self.session = SimpleNamespace(id=sid)


@pytest.fixture
def store():
    return reset_store()


def _tool(name):
    return SimpleNamespace(name=name)


def test_agent_builds():
    import droploop.agent as pkg
    assert pkg.root_agent is A.root_agent
    assert A.root_agent.name == "droploop_closeout"
    assert [a.name for a in A.root_agent.sub_agents] == ["droploop_verifier"]
    assert A.root_agent.before_tool_callback is A.verifier_gate
    text = A.closeout_instruction(None)
    assert "O-104" in text and "D-404" in text and "2310" in text


def test_live_agent_builds_offline():
    r = live.live_agent("gemini-3.1-flash-live-preview")
    assert r.model.model == "gemini-3.1-flash-live-preview"
    assert r.sub_agents[0].parent_agent is r
    assert A.root_agent.model.model == A.MODEL  # original untouched


def test_tools_map_one_to_one_to_core():
    names = [t.__name__ for t in A.root_agent.tools]
    assert names == [d["name"] for d in tool_schemas.LIVE_DECLARATIONS]
    assert set(A.WRITE_TOOLS) == set(tool_schemas.TOOL_NAMES)
    for t in A.root_agent.tools:
        core_params = [p for p in inspect.signature(getattr(core_tools, t.__name__)).parameters
                       if p not in ("actor", "session_id", "store")]
        ours = [p for p in inspect.signature(t).parameters if p != "tool_context"]
        assert ours == core_params, t.__name__


def test_tool_wrappers_write_through_core(store):
    ctx = FakeCtx()
    r = A.mark_delivered("O-101", ctx)
    assert r["ok"] and r["write_id"]
    assert store.get("orders/O-101")["status"] == "delivered"
    r = A.post_cash("O-101", 1240, ctx)
    assert r["ok"] and r["write_id"] and not r["queued_id"]


def test_verifier_gate_queues_cash_mismatch(store):
    ctx = FakeCtx()
    args = {"order_id": "O-104", "amount_inr": 1800}  # COD is 2310
    out = A.verifier_gate(_tool("post_cash"), args, ctx)
    assert out is not None and out["queued_id"] and out["write_id"] is None
    assert "approval" in out["reason"]
    pend = queue.list()
    assert len(pend) == 1 and pend[0]["action"]["amount_inr"] == 1800
    assert pend[0]["requested_by"] == "rider:R-07" and pend[0]["session_id"] == "sess-test"
    assert ctx.state[A.VERIFIER_LOG][-1]["risk"] == "needs_approval"
    assert not store.get("orders/O-104").get("cash_inr")  # nothing written


def test_verifier_gate_lets_safe_action_run(store):
    ctx = FakeCtx()
    assert A.verifier_gate(_tool("post_cash"), {"order_id": "O-101", "amount_inr": 1240}, ctx) is None
    assert A.verifier_gate(_tool("mark_delivered"), {"order_id": "O-101"}, ctx) is None
    assert A.verifier_gate(_tool("pending_approvals"), {}, ctx) is None
    assert queue.list() == []


def test_verifier_gate_unknown_order_falls_through_to_core_refusal(store):
    ctx = FakeCtx()
    assert A.verifier_gate(_tool("post_cash"), {"order_id": "O-999", "amount_inr": 5}, ctx) is None
    assert A.post_cash("O-999", 5, ctx)["ok"] is False
    assert queue.list() == []


def test_pending_approvals_lists_queue(store):
    A.verifier_gate(_tool("post_cash"), {"order_id": "O-104", "amount_inr": 1800}, FakeCtx())
    out = A.pending_approvals()
    assert out["pending"][0]["action"]["order_id"] == "O-104"


def test_daily_quota_429_moves_to_next_model(monkeypatch):
    """Free key: model 1 out of its ~20 req/day -> model 2 answers, no retry on 429."""
    import asyncio
    import os
    import subprocess
    import sys

    from google.adk.models import FallbackModel, Gemini
    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse
    from google.genai import errors, types

    assert 429 not in A.RETRY.http_status_codes
    for agent in (A.root_agent, A.verifier_agent):
        assert isinstance(agent.model, FallbackModel)
        names = [m.model for m in agent.model.models]
        assert names == A.MODELS and len(names) >= 2
        assert agent.model.model == A.MODEL == names[0]
        assert 429 in agent.model.retriable_status_codes
        for m in agent.model.models:
            assert 429 not in m.retry_options.http_status_codes

    calls = []

    async def fake_generate(self, llm_request, stream=False):
        calls.append(self.model)
        if self.model == A.MODELS[0]:
            raise errors.ClientError(429, {"error": {
                "code": 429, "status": "RESOURCE_EXHAUSTED",
                "message": "quotaId GenerateRequestsPerDayPerProjectPerModel-FreeTier"}})
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="ok")]))

    monkeypatch.setattr(Gemini, "generate_content_async", fake_generate)

    async def run(model):
        req = LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text="hi")])])
        return [r async for r in model.generate_content_async(req)]

    for agent in (A.root_agent, A.verifier_agent):
        calls.clear()
        out = asyncio.run(run(agent.model))
        assert [r.content.parts[0].text for r in out] == ["ok"]
        assert calls == A.MODELS[:2]

    # the env list is read in order (owner can put a fresh model first)
    env = dict(os.environ, DROPLOOP_ADK_MODEL="m-b, m-a")
    got = subprocess.run([sys.executable, "-B", "-c",
                          "from droploop.agent import agent as A;"
                          "print(A.MODELS, A.MODEL, [m.model for m in A.root_agent.model.models])"],
                         env=env, capture_output=True, text=True, check=True).stdout.strip()
    want = ["m-b", "m-a"] + A.DEFAULT_MODELS  # override first, then the defaults
    assert got == f"{want} m-b {want}"


RETIRED_404_PROBE = """
import asyncio
from google.adk.models import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import errors, types
from droploop.agent import agent as A

calls = []

async def fake_generate(self, llm_request, stream=False):
    calls.append(self.model)
    if self.model == "gemini-2.5-flash":
        raise errors.ClientError(404, {"error": {
            "code": 404, "status": "NOT_FOUND",
            "message": "This model models/gemini-2.5-flash is no longer available to new users."}})
    yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="ok")]))

Gemini.generate_content_async = fake_generate

async def run(model):
    req = LlmRequest(contents=[types.Content(role="user", parts=[types.Part(text="hi")])])
    return [r.content.parts[0].text async for r in model.generate_content_async(req)]

for agent in (A.root_agent, A.verifier_agent):
    calls.clear()
    print(asyncio.run(run(agent.model)), calls,
          sorted(agent.model.retriable_status_codes),
          all(404 not in m.retry_options.http_status_codes for m in agent.model.models))
print(A.MODELS)
"""


def test_retired_model_404_falls_to_default():
    """A brief that names only a retired model (404 "no longer available to new
    users") still runs: the defaults follow the override and 404 moves on."""
    import os
    import subprocess
    import sys

    from google.adk.models import FallbackModel

    assert 404 not in A.RETRY.http_status_codes
    # the override also names a default: it must appear once, at the override's place
    env = dict(os.environ, DROPLOOP_ADK_MODEL="gemini-2.5-flash, gemini-3-flash-preview")
    out = subprocess.run([sys.executable, "-B", "-c", RETIRED_404_PROBE], env=env,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr[-2000:]
    lines = out.stdout.strip().splitlines()
    codes = sorted(FallbackModel.DEFAULT_STATUS_CODES | {404})  # 404 added, nothing else
    want = f"['ok'] ['gemini-2.5-flash', 'gemini-3-flash-preview'] {codes} True"
    assert lines[:2] == [want, want]
    assert lines[2] == str(["gemini-2.5-flash"] + A.DEFAULT_MODELS)


def test_instruction_spells_letter_prefixed_flats():
    from droploop.core.tool_schemas import FLAT_SPELL_RULE
    assert FLAT_SPELL_RULE in A.closeout_instruction(FakeCtx())
