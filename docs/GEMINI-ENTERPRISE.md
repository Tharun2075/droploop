# DropLoop on Gemini Enterprise

**Status: tested locally / not deployed.**
The agent runs locally with `adk run` and `adk web`, and through the ADK eval suite, on the Gemini API.
It has never been deployed to Agent Engine, and it is not registered in Gemini Enterprise.
The live (native-audio) path builds offline, but a full audio round-trip has not been tested.

## What it is

`droploop/agent` is an ADK multi-agent app:

- **`droploop_closeout`** (the root agent) is the rider's Hinglish close-out listener.
  - It reads every order id and rupee amount back to the rider.
  - It waits for "haan", then turns one sentence into several tool calls: `mark_delivered`, `post_cash`, `book_reattempt` and `cancel_order`.
  - These tools are 1:1 wrappers over `droploop.core.tools`.
- **Verifier gate** (`before_tool_callback`): every write is first checked by `droploop.core.verifier`.
  - Risky actions go to the dispatcher approval queue, and the tool is skipped. Nothing is written.
  - Risky means: cash that differs from the COD amount by more than Rs 100, a re-attempt after the SLA, cancelling a delivered or paid order, or cash entered after the day sheet is closed.
- **`droploop_verifier`** (a sub-agent) explains in Hinglish what is pending and why.

Cash is only recorded. No money is ever moved.

## Run locally (no billing needed)

```bash
uv sync --extra agent
export GOOGLE_API_KEY=...            # AI Studio key, free tier
export GOOGLE_GENAI_USE_VERTEXAI=0
uv run adk run droploop/agent        # terminal chat
uv run adk web droploop              # browser UI, pick "agent"
uv run python evals/build_evalset.py # regenerate evalset with today's dates
uv run adk eval droploop/agent evals/droploop_closeout.evalset.json \
    --config_file_path evals/test_config.json
uv run pytest tests/agent -q         # offline checks
PYTHONPATH=$PWD uv run python -m droploop.agent.live --text "A-101 de diya, 1240 cash"  # Live API (untested end to end)
```

- To pick a model, set `DROPLOOP_ADK_MODEL`. The default is `gemini-3.8-flash`, because `gemini-2.5-flash` is closed to new keys.
  The eval run on 2026-11-29 used `gemini-3-flash-preview` (7/7 scored cases passed, see `.reports/adk-eval.txt`).
- To pick the live model, set `DROPLOOP_ADK_LIVE_MODEL`. The default is `gemini-3.1-flash-live-preview`.
- Retries with backoff on 429/503 are built in.

## Deploy to Vertex AI Agent Engine (needs billing)

`deploy/agent_engine.py` wraps `root_agent` in `AdkApp` and calls `agent_engines.create`.
By default it only prints its plan. It deploys only when you pass `--yes-deploy`.

```bash
pip install "google-cloud-aiplatform[agent_engines,adk]"
gcloud auth application-default login
gcloud services enable aiplatform.googleapis.com storage.googleapis.com --project YOUR_PROJECT
gcloud storage buckets create gs://YOUR_PROJECT-agent-staging --location asia-south1
python deploy/agent_engine.py --yes-deploy --region asia-south1
# prints: resource: projects/<PROJECT_NUMBER>/locations/asia-south1/reasoningEngines/<ID>
```

The region is `asia-south1` (Mumbai), which is on the Agent Runtime locations list.

- ADK deploy guide: https://google.github.io/adk-docs/deploy/agent-engine/
- Agent Engine deploy: https://docs.cloud.google.com/vertex-ai/generative-ai/docs/agent-engine/deploy
- Locations: https://docs.cloud.google.com/gemini-enterprise-agent-platform/resources/agent-locations

In production the store would be Firestore (`droploop.core` already has a Firestore backend).
The in-memory store resets on every instance.

## Register in Gemini Enterprise

Source: https://docs.cloud.google.com/gemini/enterprise/docs/register-and-manage-an-adk-agent

**Prerequisites**

- You have the Gemini Enterprise Admin role (`roles/discoveryengine.agentspaceAdmin`).
- The Discovery Engine API is enabled: `gcloud services enable discoveryengine.googleapis.com`.
- A Gemini Enterprise app exists.
- The agent is deployed on Agent Engine.
- The Discovery Engine service agent has the **Vertex AI User** and **Vertex AI Viewer** roles, so it can invoke the agent.
- **Location rule:** the app location must match the agent's region.
  - A `global` app accepts any supported region, including `asia-south1`.
  - A `us` app needs a `us-*` region.
  - An `eu` app needs a `europe-*` region.
  - So for an agent in `asia-south1`, create the Gemini Enterprise app as **global**.
- Cross-project agents need extra grants: https://docs.cloud.google.com/gemini/enterprise/docs/configure-cross-project-adk-agents

**Console**

1. In the Google Cloud console, go to **Gemini Enterprise**, then click your app.
2. Click **Agents**, then **Add agent**.
3. Under **Custom agent via Agent Engine/Agent Runtime**, click **Add**.
4. Skip **Authorizations**. DropLoop needs no user OAuth. Click **Next**.
5. Fill in the form, then click **Create**:
   - Agent name: `DropLoop close-out`
   - Description: the text in `root_agent.description`
   - Resource path: `projects/<PROJECT_ID>/locations/asia-south1/reasoningEngines/<ID>`

**REST (same result)**

```bash
curl -X POST \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "Content-Type: application/json" \
  -H "X-Goog-User-Project: YOUR_PROJECT" \
  "https://global-discoveryengine.googleapis.com/v1alpha/projects/YOUR_PROJECT/locations/global/collections/default_collection/engines/<APP_ID>/assistants/default_assistant/agents" \
  -d '{
    "displayName": "DropLoop close-out",
    "description": "Hinglish close-out agent for delivery riders; risky actions go to dispatcher approval.",
    "adkAgentDefinition": {"provisionedReasoningEngine": {
      "reasoningEngine": "projects/YOUR_PROJECT/locations/asia-south1/reasoningEngines/<ID>"}}
  }'
```

Each registration uses one unit of the daily agent-creation quota.
As an alternative, the Agent Starter Pack has a `register-gemini-enterprise` command:
https://googlecloudplatform.github.io/agent-starter-pack/cli/register_gemini_enterprise.html

## What needs billing

The GCP project `YOUR_PROJECT` has **no billing linked**. Nothing below has been created.

| Step | Billed? |
|---|---|
| Local `adk run` / `adk web` / `adk eval` on an AI Studio key | No (free tier, about 20 requests/day/model) |
| Vertex AI Agent Engine deploy and runtime (vCPU/memory hours) | Yes |
| Cloud Storage staging bucket | Yes (small) |
| Gemini model calls on Vertex AI from the deployed agent | Yes |
| Firestore (production store) | Free quota, then billed |
| Gemini Enterprise app plus licence for users | Yes (trial or licence) |

The plan is to deploy and register only after shortlisting, using the $100 contest credits.
The owner links billing. Agents and scripts never do.
