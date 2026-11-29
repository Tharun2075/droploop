#!/usr/bin/env bash
# Deploy the DropLoop FastAPI proxy (app.py: rider + dispatch WebSockets) to Cloud Run.
#   deploy/cloud_run.sh --dry-run            print the exact commands, run nothing
#   deploy/cloud_run.sh --project P          deploy (BILLED: needs billing linked by the owner)
# The Gemini key comes from Secret Manager (secret "gemini-api-key"), never from an
# env literal; create it once with:
#   printf %s "$KEY" | gcloud secrets create gemini-api-key --data-file=- --replication-policy=automatic
#   openssl rand -hex 24 | gcloud secrets create dispatch-token --data-file=- --replication-policy=automatic
# Docs (checked 2026-11-29):
#   deploy from source (uses ./Dockerfile): https://docs.cloud.google.com/run/docs/deploying-source-code
#   secrets as env (--set-secrets NAME=SECRET:VERSION, runtime SA needs
#   roles/secretmanager.secretAccessor, no regional secrets):
#     https://docs.cloud.google.com/run/docs/configuring/services/secrets
#   WebSockets (request timeout up to 3600 s, session affinity, reconnect):
#     https://cloud.google.com/run/docs/triggers/websockets   (see deploy/PITFALLS.md)
set -euo pipefail

DRY=0
PROJECT="${DROPLOOP_GCP_PROJECT:-}"
REGION="${DROPLOOP_REGION:-asia-south1}"
SERVICE="${DROPLOOP_SERVICE:-droploop}"
SECRET="${DROPLOOP_KEY_SECRET:-gemini-api-key}"
# Pin a version number for production; "latest" is read once per instance start.
SECRET_VERSION="${DROPLOOP_KEY_VERSION:-latest}"
# The service is public (riders open it on a phone). Origin is forgeable (curl can
# send Origin == Host), so with DROPLOOP_DISPATCH_TOKEN set every approve/undo POST
# needs X-Dispatch-Token and /ws/dispatch needs ?token=, whatever the Origin
# (app.py post_allowed / token_ok). On Cloud Run (K_SERVICE) sockets with no Origin
# are refused. The token comes from Secret Manager; pin its version like the key's.
TOKEN_SECRET="${DROPLOOP_TOKEN_SECRET:-dispatch-token}"
TOKEN_VERSION="${DROPLOOP_TOKEN_VERSION:-latest}"
# gcloud account: set DROPLOOP_GCP_ACCOUNT (else gcloud's active account is used).
ACCOUNT="${DROPLOOP_GCP_ACCOUNT:-}"
# Store: firestore (default) = one shared store for every Cloud Run instance and for
# Agent Engine; needs the (default) Firestore database in native mode, created once:
#   gcloud firestore databases create --database='(default)' --location=$REGION --type=firestore-native
STORE="${DROPLOOP_STORE:-firestore}"

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --project) PROJECT="$2"; shift ;;
    --region) REGION="$2"; shift ;;
    --service) SERVICE="$2"; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
  shift
done
if [ -z "$PROJECT" ]; then
  [ "$DRY" = 1 ] && PROJECT="<project>" || { echo "--project (or DROPLOOP_GCP_PROJECT) needed" >&2; exit 2; }
fi

cd "$(dirname "$0")/.."
SA="${SERVICE}-run@${PROJECT}.iam.gserviceaccount.com"
G=(gcloud --project="$PROJECT")
[ -n "$ACCOUNT" ] && G=(gcloud --account="$ACCOUNT" --project="$PROJECT")

# Pitfalls set here (deploy/PITFALLS.md):
#  --timeout=3600        a WebSocket is one request; the default 300 s cuts the rider off
#  --session-affinity    a reconnecting rider lands on the same instance (best effort)
#  --max-instances=1     cost cap only; firestore is shared
#  --min-instances=1     one warm instance: no cold start on a judge's first turn (GCP trial credit)
#  --concurrency=80      each open socket holds one slot
CMDS=(
  "${G[*]} services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com firestore.googleapis.com"
  "${G[*]} iam service-accounts create ${SERVICE}-run --display-name=DropLoop-Cloud-Run"
  "${G[*]} secrets add-iam-policy-binding ${SECRET} --member=serviceAccount:${SA} --role=roles/secretmanager.secretAccessor"
  "${G[*]} secrets add-iam-policy-binding ${TOKEN_SECRET} --member=serviceAccount:${SA} --role=roles/secretmanager.secretAccessor"
  "${G[*]} projects add-iam-policy-binding ${PROJECT} --member=serviceAccount:${SA} --role=roles/datastore.user --condition=None --format=none"
  "${G[*]} run deploy ${SERVICE} --source=. --region=${REGION} --service-account=${SA} --allow-unauthenticated --set-secrets=GEMINI_API_KEY=${SECRET}:${SECRET_VERSION},DROPLOOP_DISPATCH_TOKEN=${TOKEN_SECRET}:${TOKEN_VERSION} --set-env-vars=DROPLOOP_STORE=${STORE},DROPLOOP_GCP_PROJECT=${PROJECT},LOG_LEVEL=INFO --timeout=3600 --session-affinity --max-instances=1 --min-instances=1 --concurrency=80 --cpu=1 --memory=512Mi"
  "${G[*]} run services describe ${SERVICE} --region=${REGION} --format='value(status.url)'"
)

if [ "$DRY" = 1 ]; then
  echo "# dry run: nothing is sent to Google Cloud. Commands that would run:"
  for c in "${CMDS[@]}"; do echo "$c"; done
  echo "# then: curl -s \$URL/health (Cloud Run reserves /healthz)  -> {\"ok\": true, \"key\": true, ...}"
  exit 0
fi

for c in "${CMDS[@]}"; do
  echo "+ $c"
  # service account / binding may already exist on a re-run; the deploy must not fail silently
  case "$c" in
    *"service-accounts create"*) eval "$c" || echo "  (exists, continuing)" ;;
    *) eval "$c" ;;
  esac
done
