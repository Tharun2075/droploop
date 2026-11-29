# Deploy DropLoop to Google Cloud and register it in Gemini Enterprise

Every script has a `--dry-run` that sends nothing. Run them first; tests check them
(`uv run --extra agent --extra a2a pytest -q tests/agent/test_deploy.py`).
Pitfalls and how we avoid them: [PITFALLS.md](PITFALLS.md). Background: [../docs/GEMINI-ENTERPRISE.md](../docs/GEMINI-ENTERPRISE.md).

## 0. Dry runs (free, no Google Cloud, ~1 min)

```bash
uv run --extra agent python deploy/agent_engine.py --dry-run     # builds AdkApp, one offline query
bash deploy/cloud_run.sh --dry-run --project P                     # prints every gcloud command
uv run python deploy/register_gemini_enterprise.py --dry-run \
  --project P --app-id APP --engine projects/N/locations/asia-south1/reasoningEngines/ID
```

## Human one-time steps (owner, console, ~20-30 min)

1. Link billing (the contest $100 credits) to project P. Scripts never link billing.
2. Create the two secrets (values are never printed). `$KEY` must be an AI Studio key from a project
   with NO billing linked (free tier), never from P: the public rider page can spend it.
   `printf %s "$KEY" | gcloud secrets create gemini-api-key --data-file=- --replication-policy=automatic --project P`
   `openssl rand -hex 24 | gcloud secrets create dispatch-token --data-file=- --replication-policy=automatic --project P`
3. Gemini Enterprise: start the subscription/trial, create an app in location **global**, note its app ID,
   assign yourself a licence (custom agents need an eligible licence for the caller).
4. Grant the Discovery Engine service agent `roles/aiplatform.user` + `roles/viewer` on P.

Before the commands: `export DROPLOOP_GCP_ACCOUNT=<your gcloud account>` (no account is kept in the
repo; unset = gcloud's active account). For prod pin `DROPLOOP_KEY_VERSION` / `DROPLOOP_TOKEN_VERSION`.
The dispatcher page asks for the `dispatch-token` value once and keeps it in that browser
(read it with `gcloud secrets versions access latest --secret dispatch-token --project P`).

## Commands (billed, in order)

| # | Command | Time |
|---|---|---|
| 1 | `bash deploy/cloud_run.sh --project P` (web app + live voice proxy, asia-south1) | 5-8 min (Cloud Build) |
| 2 | `gcloud services enable aiplatform.googleapis.com storage.googleapis.com discoveryengine.googleapis.com --project P` | 1 min |
| 3 | `gcloud storage buckets create gs://P-agent-staging --location asia-south1 --project P` | <1 min |
| 4 | `gcloud auth application-default login` then `uv run --extra agent python deploy/agent_engine.py --project P --yes-deploy` → prints `resource: projects/N/.../reasoningEngines/ID` | 5-15 min |
| 5 | `uv run python deploy/register_gemini_enterprise.py --project P --app-id APP --engine <resource> --yes-register` | 1 min (1 registration/user/day on Standard) |
| 6 | Open the GE app → Agents → "DropLoop close-out", say "O-101 ka cash 1500 liya" | 2 min |

Total: about 45-60 min, of which ~30 min is the human console work.
Optional: `uv run --extra agent --extra a2a uvicorn deploy.a2a_app:app --port 8001` serves the A2A card
(`/.well-known/agent-card.json`); calls need `Authorization: Bearer $A2A_TOKEN`.

## Cost against the $100 credits (estimate; prices NOT re-checked today, pricing pages failed to load 2026-11-29)

| Item | Basis | Estimate for a 2-week judging window |
|---|---|---|
| Cloud Run, min-instances 0, 1 vCPU/512 MiB | free tier ~180k vCPU-s, 360k GiB-s, 2M requests/month (https://cloud.google.com/run/pricing) | $0-2 |
| Cloud Build + Artifact Registry | 2,500 free build-min/month (unconfirmed), image ~0.3 GB | $0-1 |
| Agent Engine runtime | ~$0.0994/vCPU-h + ~$0.0105/GiB-h (unconfirmed, https://cloud.google.com/products/gemini-enterprise-agent-platform/pricing); an always-on instance is the big line | $15-40; **delete the engine after judging** |
| Gemini Flash on Vertex AI | ~$0.50/M input, ~$3/M output tokens (unconfirmed, https://cloud.google.com/vertex-ai/pricing); ~300 demo turns x 6k tokens | $1-3 |
| Live voice (AI Studio key on Cloud Run) | free tier key; paid only if the key is on a billed project | $0-5 |
| Gemini Enterprise licence | trial; length, seats and card requirement NOT confirmed (https://docs.cloud.google.com/gemini/enterprise/docs/licenses) | $0 on trial, else per-user/month |

Expected total: about $20-50 of the $100, almost all Agent Engine uptime. Set a budget alert at $50
(console → Billing → Budgets) before step 1.

Teardown: `gcloud run services delete droploop --region asia-south1 --project P`; delete the
reasoning engine in the console (Agent Engine → Delete); `gcloud storage rm -r gs://P-agent-staging`.
