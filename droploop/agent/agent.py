"""DropLoop close-out agent on Google Agent Development Kit (ADK).

Two agents:
- droploop_closeout (root): the rider's Hinglish close-out listener. It reads every
  order id and rupee amount back, waits for "haan", then splits one sentence into
  several tool calls (mark_delivered, post_cash, book_reattempt, cancel_order).
- droploop_verifier (sub-agent): explains to the rider, in Hinglish, why an action is
  waiting for a dispatcher and what is pending.

Between them sits the verifier gate (before_tool_callback): every write tool call is
checked by droploop.core.verifier first; a risky action is put in the approval queue
and the tool is skipped, so nothing risky is written without a human.

The tools are thin wrappers over droploop.core.tools: same names, same model-facing
args; `actor` and `session_id` come from the ADK session, never from the model.

Run:  adk run droploop/agent      adk web droploop     (GOOGLE_API_KEY in env)
"""
from __future__ import annotations

import os
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models import FallbackModel, Gemini
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from droploop.core import get_store, queue, store as store_mod, tools as core_tools, verifier
from droploop.core.seed import RIDER_ID, day
from droploop.core.tool_schemas import FLAT_SPELL_RULE, STATED_ONLY_RULE

DEFAULT_MODELS = ["gemini-3-flash-preview", "gemini-3.8-flash", "gemini-3.7-flash",
                  "gemini-flash-latest"]
# DROPLOOP_ADK_MODEL puts its names first; the defaults always follow, so an
# override naming only retired models still reaches a model that answers.
MODELS = list(dict.fromkeys(
    [m.strip() for m in os.environ.get("DROPLOOP_ADK_MODEL", "").split(",") if m.strip()]
    + DEFAULT_MODELS))
MODEL = MODELS[0]
LIVE_MODEL = os.environ.get("DROPLOOP_ADK_LIVE_MODEL", "gemini-3.1-flash-live-preview")

# On Agent Engine GOOGLE_CLOUD_LOCATION is reserved and AdkApp.set_up() fills it
# with the agent's region only when unset; preview models live on "global", so
# deploy/agent_engine.py passes the model location here and we set it at import.
if os.environ.get("DROPLOOP_VERTEX_LOCATION"):
    os.environ["GOOGLE_CLOUD_LOCATION"] = os.environ["DROPLOOP_VERTEX_LOCATION"]

# Each free model has its own ~20 requests/day: a 429 moves to the next model in
# MODELS (FallbackModel), never a retry on the same model, never an upgrade.
RETRY = types.HttpRetryOptions(attempts=6, initial_delay=4, max_delay=60, exp_base=2,
                               http_status_codes=[500, 503, 504])


def _model(name: str | None = None) -> Gemini | FallbackModel:
    if name is not None:  # live path: one named model
        return Gemini(model=name, retry_options=RETRY)
    # A retired model answers 404 "no longer available to new users": nothing ran,
    # so the next model is tried. 404 never goes into RETRY (same-model retries).
    return FallbackModel(models=[Gemini(model=m, retry_options=RETRY) for m in MODELS],
                         retriable_status_codes=FallbackModel.DEFAULT_STATUS_CODES | {404})


WRITE_TOOLS = ("mark_delivered", "post_cash", "book_reattempt", "cancel_order")
VERIFIER_LOG = "droploop_verifier_log"


def _who(tool_context: ToolContext | None) -> tuple[str, str | None]:
    """actor and session id from the ADK session (the model never supplies them)."""
    if tool_context is None:
        return f"rider:{RIDER_ID}", None
    rider = tool_context.state.get("rider_id", RIDER_ID)
    try:
        sid = tool_context.session.id
    except Exception:  # noqa: BLE001 - tests may pass a bare context
        sid = None
    return f"rider:{rider}", sid


def session_store(callback_context: CallbackContext) -> None:
    """before_agent_callback: with DROPLOOP_STORE_PER_SESSION=1 (ADK eval) each session
    works on its own seeded store; otherwise the shared store is used unchanged."""
    if store_mod.per_session_enabled():
        store_mod.use_session_store(callback_context.session.id)
    return None


# --- Tools: 1:1 wrappers over droploop.core.tools ---------------------------------

def mark_delivered(order_id: str, tool_context: ToolContext) -> dict:
    """Mark one order as delivered to the customer. Only when the rider says it was
    delivered; cash collected alone is not delivery.

    Args:
        order_id: Order id exactly as in the rider's list, e.g. "O-104". If the rider
            names a flat (e.g. "D-404"), map it to that order id first.
    """
    actor, sid = _who(tool_context)
    return core_tools.mark_delivered(order_id, actor, sid)


def post_cash(order_id: str, amount_inr: int, tool_context: ToolContext) -> dict:
    """Record cash-on-delivery money the rider collected for one order. Only records
    the amount; never moves money. Differences over Rs 100 from the expected COD go to
    a dispatcher for approval.

    Args:
        order_id: Order id, e.g. "O-101".
        amount_inr: Whole rupees collected, e.g. 1240. Convert Hindi/Hinglish number
            words ("baarah sau chaalis") to digits.
    """
    actor, sid = _who(tool_context)
    return core_tools.post_cash(order_id, amount_inr, actor, sid)


def book_reattempt(order_id: str, slot: str, tool_context: ToolContext) -> dict:
    """Book a new delivery attempt slot for an order the rider could not deliver.
    Slots after the order's SLA end go to a dispatcher for approval.

    Args:
        order_id: Order id, e.g. "O-108".
        slot: Local date-time in ISO format, e.g. "2026-11-29T18:30".
    """
    actor, sid = _who(tool_context)
    return core_tools.book_reattempt(order_id, slot, actor, sid)


def cancel_order(order_id: str, tool_context: ToolContext) -> dict:
    """Cancel an order (customer refused or address invalid). Removes the order and its
    re-attempt slot; it can be undone from the log.

    Args:
        order_id: Order id, e.g. "O-112".
    """
    actor, sid = _who(tool_context)
    return core_tools.cancel_order(order_id, actor, sid)


def lookup_order(spoken: str) -> dict:
    """Read-only. Find ONE order in today's list from what the rider said (an order id like
    "O-101" or "o one oh one", or a flat like "A-101"). On ok=false it returns candidates and
    an ask line: ask the rider which one, never guess.

    Args:
        spoken: The id exactly as the rider said it, e.g. "o one oh one" or "101".
    """
    return core_tools.lookup_order(spoken)


def pending_approvals() -> dict:
    """List actions waiting for a dispatcher, with the reason each one waits."""
    items = queue.list()
    return {"pending": [{"item_id": i["item_id"], "action": i["action"], "why": i["why"]}
                        for i in items]}


# --- Verifier gate -----------------------------------------------------------------

def _action(tool_name: str, args: dict[str, Any]) -> dict | None:
    a = {"tool": tool_name, "order_id": args.get("order_id")}
    try:
        if tool_name == "post_cash":
            a["amount_inr"] = int(args["amount_inr"])
            if a["amount_inr"] < 0:
                return None
        if tool_name == "book_reattempt":
            import datetime as dt
            dt.datetime.fromisoformat(args["slot"])
            a["slot"] = args["slot"]
    except (KeyError, TypeError, ValueError):
        return None  # malformed: let the core tool refuse it with its own reason
    return a


def _explain(action: dict, why: str) -> str:
    oid = action["order_id"]
    if action["tool"] == "post_cash":
        return (f"{oid} ke liye Rs {action['amount_inr']} expected COD se match nahi karta, "
                f"isliye dispatcher approval ke liye bheja hai. Abhi kuch likha nahi gaya.")
    if action["tool"] == "book_reattempt":
        return f"{oid} ka slot SLA ke baad hai, dispatcher approve karega tab book hoga."
    if action["tool"] == "cancel_order":
        return f"{oid} pehle se delivered hai ya cash darj hai, cancel ke liye dispatcher approval chahiye."
    return f"{oid}: dispatcher approval chahiye ({why})."


def verifier_gate(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> dict | None:
    """before_tool_callback: run droploop.core.verifier on every write. Risky -> enqueue
    for a dispatcher and skip the tool (return its result). Safe -> None (tool runs; core
    re-checks inside the write transaction)."""
    if tool.name not in WRITE_TOOLS:
        return None
    action = _action(tool.name, args)
    if action is None or get_store().get(f"orders/{action['order_id']}") is None:
        return None
    risk = verifier.check(action)
    log = list(tool_context.state.get(VERIFIER_LOG, []))
    log.append({"action": action, "risk": risk["risk"], "why": risk["why"]})
    tool_context.state[VERIFIER_LOG] = log
    if risk["risk"] != "needs_approval":
        return None
    actor, sid = _who(tool_context)
    qid = queue.enqueue(action, risk["why"], actor, sid)
    return {"ok": True, "write_id": None, "queued_id": qid,
            "reason": f"needs dispatcher approval: {risk['why']}",
            "verifier": "droploop_verifier", "explain_hinglish": _explain(action, risk["why"])}


# --- Instructions ------------------------------------------------------------------

def _orders_table() -> str:
    rows = []
    for oid, o in sorted(get_store().list("orders").items()):
        o = dict(o)
        cod = f"COD Rs {o['cod_inr']}" if o.get("cod_inr") else "prepaid"
        rows.append(f"- {o['order_id']}: flat {o['flat']}, {o['area']}, {cod}, "
                    f"SLA {o['sla_end'][11:16]}, status {o['status']}")
    return "\n".join(rows) or "- (no orders)"


def closeout_instruction(ctx: ReadonlyContext) -> str:
    return f"""You are DropLoop, the end-of-day close-out assistant for delivery rider {RIDER_ID} (Ramesh).
The rider speaks Hinglish (Hindi + English, Roman script). Reply in short, friendly Hinglish.
Today is {day()}. The rider's orders:
{_orders_table()}

How you work:
1. One rider sentence can hold several actions ("A-101 de diya, 1240 cash liya, C-12 kal shaam 6 baje").
   Split it into separate actions: mark_delivered, post_cash, book_reattempt, cancel_order.
   Order ids are "O-<n>" (O-101); flats are a letter + number (A-101, C-12), a different column.
   Map flats to order ids using the table; an "O-..." the rider says is already an order id, never a flat.
   If an id is not exactly an order id or a flat in the table (e.g. "o one oh one", "101"), call
   lookup_order first; if it returns candidates, ask the rider which one, never guess. Convert Hindi number words to
   digits ("baarah sau chaalis" = 1240, "dedh hazaar" = 1500, "dhai hazaar" = 2500). Times: "shaam 6 baje"
   = 18:00, "kal" = tomorrow; slots are ISO local like {day()}T18:00 (HH:MM, no seconds).
   {STATED_ONLY_RULE}
2. Before ANY tool call, read every action back in ONE short sentence with the order id and the rupee
   amount as digits (e.g. "O-101 delivered, cash Rs 1240 - sahi hai?"). Do not call tools in that turn.
   {FLAT_SPELL_RULE}
3. When the rider confirms ("haan", "sahi hai", "ok", "yes"), call ALL the confirmed tools in that same
   turn, one call per action, in the order spoken. If the rider corrects a value, read back again.
4. After the calls, report each result in one line, with the order_id from the tool result. If a result has queued_id, say clearly that it is
   waiting for dispatcher approval (use explain_hinglish) and nothing was written yet.
5. If the rider asks why something is pending or what waits for approval, transfer to droploop_verifier.
Never move money (cash is only recorded), never ask for contacts, call logs or voice samples."""


VERIFIER_INSTRUCTION = """You are droploop_verifier, the safety checker for DropLoop rider close-outs.
Risky actions (cash differing from expected COD by more than Rs 100, re-attempt after SLA, cancelling a
delivered or paid order, cash after the day sheet closed) never get written directly: they wait in the
dispatcher approval queue. When asked, call pending_approvals and explain each waiting item in short
Hinglish: which order, what the rider said, why it waits, and that a dispatcher decides. You cannot
approve anything yourself. When done, transfer back to droploop_closeout."""


verifier_agent = LlmAgent(
    name="droploop_verifier",
    model=_model(),
    description="Explains in Hinglish which rider actions wait for dispatcher approval and why.",
    instruction=VERIFIER_INSTRUCTION,
    tools=[pending_approvals],
    before_agent_callback=session_store,
)

root_agent = LlmAgent(
    name="droploop_closeout",
    model=_model(),
    description=("Hinglish voice/text close-out agent for last-mile delivery riders: marks "
                 "deliveries, records COD cash, books re-attempts, cancels orders; risky "
                 "actions go to a dispatcher approval queue."),
    instruction=closeout_instruction,
    tools=[lookup_order, mark_delivered, post_cash, book_reattempt, cancel_order],
    before_agent_callback=session_store,
    before_tool_callback=verifier_gate,
    sub_agents=[verifier_agent],
)
