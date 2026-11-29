"""Register the deployed DropLoop agent (Agent Engine) in a Gemini Enterprise app.

    python deploy/register_gemini_enterprise.py --dry-run \
        --project P --app-id APP --engine projects/N/locations/asia-south1/reasoningEngines/ID
        prints the exact REST requests; nothing is sent.
    ... --yes-register     sends them with an access token from
        `gcloud auth print-access-token` (the token is never printed).

Facts (checked 2026-11-29):
  register: POST https://{global|us|eu}-discoveryengine.googleapis.com/v1alpha/projects/P/
    locations/{loc}/collections/default_collection/engines/APP/assistants/default_assistant/agents
    body displayName, description, icon.uri, adkAgentDefinition.provisionedReasoningEngine.reasoningEngine;
    header X-Goog-User-Project; role roles/discoveryengine.agentspaceAdmin; a global app
    takes agents from any region; quota 1 registration/user/day on Standard, 10 on Plus.
    https://docs.cloud.google.com/gemini/enterprise/docs/register-and-manage-an-adk-agent
  create app (optional, console is easier):
    https://docs.cloud.google.com/gemini/enterprise/docs/create-app
  the caller needs an active eligible licence to create custom agents:
    https://docs.cloud.google.com/gemini/enterprise/docs/licenses-faqs
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request

ACCOUNT = os.environ.get("DROPLOOP_GCP_ACCOUNT", "")  # empty = gcloud active account
ENGINE_RE = re.compile(r"^projects/[^/]+/locations/[a-z0-9-]+/reasoningEngines/[^/]+$")
ICON = "https://fonts.gstatic.com/s/i/short-term/release/googlesymbols/two_wheeler/default/24px.svg"

# Human one-time steps (no script can do these for the owner):
HUMAN_STEPS = [
    "Link billing to the project in the console (scripts never link billing)",
    "Start a Gemini Enterprise subscription or trial and create an app (location global) "
    "in console.cloud.google.com/gemini-enterprise; note the app ID",
    "Assign yourself a Gemini Enterprise licence in that app (needed to create custom agents)",
    "Grant the Discovery Engine service agent "
    "(service-<PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com) "
    "roles/aiplatform.user and roles/viewer on the agent project",
]


def register_request(project: str, app_id: str, engine: str, location: str = "global",
                     display_name: str = "DropLoop close-out",
                     description: str = "Rider end-of-shift close-out: cash, returns, "
                     "handovers, checked before any write") -> dict:
    if not ENGINE_RE.match(engine):
        raise ValueError(f"engine must look like projects/N/locations/R/reasoningEngines/ID, got {engine!r}")
    base = f"https://{location}-discoveryengine.googleapis.com" if location != "global" \
        else "https://global-discoveryengine.googleapis.com"
    url = (f"{base}/v1alpha/projects/{project}/locations/{location}/collections/default_collection"
           f"/engines/{app_id}/assistants/default_assistant/agents")
    body = {"displayName": display_name, "description": description, "icon": {"uri": ICON},
            "adkAgentDefinition": {"provisionedReasoningEngine": {"reasoningEngine": engine}}}
    return {"method": "POST", "url": url,
            "headers": {"Authorization": "Bearer <gcloud auth print-access-token>",
                        "Content-Type": "application/json", "X-Goog-User-Project": project},
            "body": body}


def send(req: dict, account: str) -> dict:
    cmd = ["gcloud", "auth", "print-access-token"] + ([f"--account={account}"] if account else [])
    token = subprocess.run(cmd,
                           check=True, capture_output=True, text=True).stdout.strip()
    headers = dict(req["headers"], Authorization=f"Bearer {token}")
    r = urllib.request.Request(req["url"], data=json.dumps(req["body"]).encode(),
                               headers=headers, method=req["method"])
    with urllib.request.urlopen(r, timeout=60) as resp:
        return json.loads(resp.read() or b"{}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", required=True)
    p.add_argument("--app-id", required=True, help="Gemini Enterprise app (engine) ID")
    p.add_argument("--engine", required=True,
                   help="projects/N/locations/R/reasoningEngines/ID from deploy/agent_engine.py")
    p.add_argument("--location", default="global", choices=["global", "us", "eu"])
    p.add_argument("--account", default=ACCOUNT)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--yes-register", action="store_true")
    a = p.parse_args(argv)
    try:
        req = register_request(a.project, a.app_id, a.engine, a.location)
    except ValueError as e:
        p.error(str(e))
    print("human one-time steps first:")
    for i, s in enumerate(HUMAN_STEPS, 1):
        print(f"  {i}. {s}")
    print("request:", json.dumps(req, indent=1))
    if a.dry_run or not a.yes_register:
        print("dry run: nothing sent" if a.dry_run else "plan only (pass --yes-register)")
        return 0
    out = send(req, a.account)
    print("registered:", out.get("name"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
