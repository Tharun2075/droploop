"""Deploy the DropLoop ADK agent to Vertex AI Agent Engine (Agent Runtime).

Three modes:
    python deploy/agent_engine.py --dry-run      # no Google Cloud at all
        builds AdkApp(root_agent) locally, runs ONE local query through it with an
        offline scripted model, prints the exact create() config. Safe any time.
    python deploy/agent_engine.py --project P    # prints the plan only
    python deploy/agent_engine.py --project P --yes-deploy
        really creates the Agent Engine resource. BILLED: needs a project with
        billing linked (the owner links it; scripts never do).

Prerequisites for --yes-deploy (deploy/README.md has the full path):
    gcloud auth application-default login
    gcloud services enable aiplatform.googleapis.com storage.googleapis.com
    gcloud storage buckets create gs://P-agent-staging --location asia-south1

API names checked 2026-11-29 against the installed SDK
(google-cloud-aiplatform 2.10.0, google-adk 2.15.1) and the docs:
  AdkApp(agent=...), stream_query / async_stream_query,
  async_create_session:
    https://docs.cloud.google.com/vertex-ai/generative-ai/docs/agent-engine/develop/adk
    https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/runtime/create-an-adk-agent
  vertexai.Client(project, location).agent_engines.create(agent=, config={...})
  (setup page; the newer deploy page names it client.runtimes.create, which the
  installed SDK does not have yet), config keys requirements, extra_packages,
  staging_bucket (SDK field), display_name, description, env_vars, agent_framework;
  reserved env vars listed in RESERVED_ENV:
    https://docs.cloud.google.com/gemini-enterprise-agent-platform/build/runtime/setup
    https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/runtime/deploy-an-agent
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import sys
from typing import AsyncGenerator

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REQUIREMENTS = [
    "google-cloud-aiplatform[agent_engines,adk]>=2.10",
    "google-adk>=2.15.1",
    "google-genai>=2.34",
    "google-cloud-firestore>=2.16",
]
# Inside Agent Engine the agent calls Gemini on Vertex AI with the runtime's own
# service account: no API key is shipped. GOOGLE_CLOUD_LOCATION/PROJECT are
# reserved by Agent Engine (deploy doc, "env_vars"), so the model location goes in
# DROPLOOP_VERTEX_LOCATION; droploop/agent/agent.py applies it. Preview models
# (gemini-3-flash-preview) are served from the global endpoint.
ENV_VARS = {
    "GOOGLE_GENAI_USE_VERTEXAI": "1",
    "DROPLOOP_VERTEX_LOCATION": "global",
}
RESERVED_ENV = {"GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_QUOTA_PROJECT", "GOOGLE_CLOUD_LOCATION",
                "PORT", "K_SERVICE", "K_REVISION", "K_CONFIGURATION",
                "GOOGLE_APPLICATION_CREDENTIALS"}
DRY_RUN_MESSAGE = "haan, O-101 ka cash 1500 liya"


def env_vars(store: str = "firestore", project: str | None = None) -> dict:
    """ENV_VARS plus the store: Firestore by default, so Agent Engine and Cloud Run
    read one shared queue (an in-memory store is one per instance: the verifier on
    the next turn may land on another instance and see an empty queue)."""
    env = dict(ENV_VARS, DROPLOOP_STORE=store)
    if store == "firestore" and project:
        env["DROPLOOP_GCP_PROJECT"] = project
    return env


def deploy_config(bucket: str, display_name: str, description: str,
                  store: str = "firestore", project: str | None = None) -> dict:
    """The config dict passed to client.agent_engines.create (one source of truth)."""
    return {
        "requirements": REQUIREMENTS,
        "extra_packages": ["droploop"],  # relative to the repo root (cwd at create)
        "staging_bucket": bucket,
        "display_name": display_name,
        "description": description,
        "env_vars": env_vars(store, project),
        "agent_framework": "google-adk",
        # Lowest allowed (SDK range [0, 10], default 1): scale to zero when idle,
        # one instance at most, so the free-trial credit is not spent on idle replicas.
        "min_instances": 0,
        "max_instances": 1,
    }


def scripted_model():
    """An offline stand-in for Gemini: first turn calls post_cash(O-101, 1500), the
    turn after the tool result says what happened. Proves AdkApp + session + tools +
    verifier gate work locally without any network."""
    from google.adk.models import BaseLlm, LlmResponse
    from google.genai import types

    class ScriptedLlm(BaseLlm):
        model: str = "scripted-offline"

        async def generate_content_async(self, llm_request, stream: bool = False
                                         ) -> AsyncGenerator[LlmResponse, None]:
            last = llm_request.contents[-1] if llm_request.contents else None
            resp = next((p.function_response for p in (last.parts or [])
                         if p.function_response), None) if last else None
            if resp is None:
                part = types.Part(function_call=types.FunctionCall(
                    name="post_cash", args={"order_id": "O-101", "amount_inr": 1500}))
            else:
                r = resp.response or {}
                text = (r.get("explain_hinglish") or
                        f"O-101 cash Rs 1500 darj: write_id {r.get('write_id')}")
                part = types.Part(text=text)
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    return ScriptedLlm()


def build_app(region: str = "asia-south1"):
    """AdkApp around a copy of root_agent whose model is the offline script.
    AdkApp reads a project id at construction; a placeholder is enough because
    sessions stay in memory (no GOOGLE_CLOUD_AGENT_ENGINE_ID) and no model is called."""
    import vertexai
    from vertexai.agent_engines import AdkApp

    from droploop.agent import root_agent

    vertexai.init(project="droploop-dry-run", location=region)
    model = scripted_model()
    sub = [s.model_copy(update={"model": model}) for s in root_agent.sub_agents]
    agent = root_agent.model_copy(update={"model": model, "sub_agents": sub,
                                          "parent_agent": None})
    for s in sub:
        s.parent_agent = agent
    return AdkApp(agent=agent)


async def local_query(app, message: str = DRY_RUN_MESSAGE) -> list[dict]:
    """One query through AdkApp's own local session service (in-memory)."""
    session = await app.async_create_session(user_id="dry-run-rider")
    sid = session["id"] if isinstance(session, dict) else session.id
    events = []
    async for ev in app.async_stream_query(user_id="dry-run-rider", session_id=sid,
                                           message=message):
        events.append(ev)
    return events


def summarize(events: list[dict]) -> list[str]:
    lines = []
    for ev in events:
        for part in (ev.get("content") or {}).get("parts") or []:
            if part.get("function_call"):
                fc = part["function_call"]
                lines.append(f"{ev.get('author')}: call {fc['name']}({json.dumps(fc.get('args'))})")
            elif part.get("function_response"):
                r = part["function_response"].get("response") or {}
                lines.append(f"{ev.get('author')}: result queued_id={r.get('queued_id')} "
                             f"write_id={r.get('write_id')}")
            elif part.get("text"):
                lines.append(f"{ev.get('author')}: {part['text']}")
    return lines


def dry_run(a) -> int:
    from droploop.agent import root_agent

    cfg = deploy_config(a.bucket or "gs://<project>-agent-staging", a.display_name,
                        root_agent.description, a.store, a.project)
    print(f"plan: vertexai.Client(project={a.project or '<project>'}, "
          f"location={a.region}).agent_engines.create(agent=AdkApp(root_agent), config=)")
    print("config:", json.dumps(cfg, indent=1))
    app = build_app(a.region)
    print(f"local AdkApp built: agent={app._tmpl_attrs['agent'].name} model=scripted-offline")
    print(f"local query: {DRY_RUN_MESSAGE!r}")
    lines = summarize(asyncio.run(local_query(app)))
    for line in lines:
        print("  " + line)
    print("dry run OK: nothing was sent to Google Cloud" if lines else "dry run FAILED: no events")
    return 0 if lines else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", default=os.environ.get("DROPLOOP_GCP_PROJECT"))
    # asia-south1 (Mumbai) is on the Agent Runtime locations list:
    # https://docs.cloud.google.com/gemini-enterprise-agent-platform/resources/agent-locations
    p.add_argument("--region", default="asia-south1")
    p.add_argument("--bucket", default=None, help="staging bucket (default gs://<project>-agent-staging)")
    p.add_argument("--display-name", default="DropLoop close-out")
    p.add_argument("--store", choices=["firestore", "memory"], default="firestore",
                   help="DROPLOOP_STORE inside Agent Engine (firestore = shared with Cloud Run)")
    p.add_argument("--dry-run", action="store_true",
                   help="build AdkApp locally and run one offline query; no Google Cloud")
    p.add_argument("--yes-deploy", action="store_true",
                   help="really create the Agent Engine resource (billed)")
    p.add_argument("--update", metavar="RESOURCE", default=None,
                   help="with --yes-deploy: update this existing reasoningEngine in place "
                        "(keeps the id the GE registration points at) instead of creating one")
    a = p.parse_args(argv)
    if a.project and not a.bucket:
        a.bucket = f"gs://{a.project}-agent-staging"

    if a.dry_run:
        return dry_run(a)
    if not a.project:
        p.error("--project (or DROPLOOP_GCP_PROJECT) is needed unless --dry-run")

    from droploop.agent import root_agent

    cfg = deploy_config(a.bucket, a.display_name, root_agent.description, a.store, a.project)
    print(f"plan: agent_engines.create(droploop_closeout) project={a.project} "
          f"region={a.region} staging={a.bucket}")
    if not a.yes_deploy:
        print("plan only (pass --yes-deploy after billing is linked)")
        return 0

    import vertexai
    from vertexai.agent_engines import AdkApp

    os.chdir(ROOT)  # extra_packages paths are relative to the repo root
    creds = None
    if os.environ.get("DROPLOOP_GCP_TOKEN"):  # gcloud auth print-access-token --account=...
        from google.oauth2.credentials import Credentials
        creds = Credentials(os.environ["DROPLOOP_GCP_TOKEN"], quota_project_id=a.project)
    vertexai.init(project=a.project, location=a.region, credentials=creds,
                  staging_bucket=a.bucket)
    client = vertexai.Client(project=a.project, location=a.region, credentials=creds)
    if a.update:
        remote = client.agent_engines.update(
            name=a.update, agent=AdkApp(agent=root_agent), config=cfg)
    else:
        remote = client.agent_engines.create(
            agent=AdkApp(agent=root_agent), config=cfg)
    # projects/<num>/locations/<region>/reasoningEngines/<id>: the input of
    # deploy/register_gemini_enterprise.py
    print("resource:", remote.api_resource.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
