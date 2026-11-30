#!/usr/bin/env bash
# Build the GTM agent and deploy it to Cloud Run.
#
# Normally GitHub Actions runs this on every merge to main that changes gtm_agent/
# (.github/workflows/gtm-agent.yml). To deploy by hand from the repository root:
#   PROJECT_ID=applied-ai-portfolio gtm_agent/deploy/deploy.sh
#
# Needs the one-time setup in gtm_agent/one_time_setup/ to have been done once.
set -euo pipefail

PROJECT_ID=${PROJECT_ID:?set PROJECT_ID, e.g. applied-ai-portfolio}
REGION=${REGION:-us-central1}
SERVICE=${SERVICE:-gtm-agent}
RUNTIME_SA="gtm-agent-runtime@${PROJECT_ID}.iam.gserviceaccount.com"
AGENT_DIR="$(cd "$(dirname "$0")/.." && pwd)"   # gtm_agent/, where the Dockerfile is
GRAPHS_DIR="$(cd "$AGENT_DIR/../gtm_agent_graphs" && pwd)"

# Cloud Run builds from one folder, so put the agent and the graphs it calls together in a
# temporary build folder: gtm_agent/'s files at the top, gtm_agent_graphs/ inside it.
SOURCE_DIR="$(mktemp -d)"
trap 'rm -rf "$SOURCE_DIR"' EXIT
cp -R "$AGENT_DIR/." "$SOURCE_DIR/"
cp -R "$GRAPHS_DIR" "$SOURCE_DIR/gtm_agent_graphs"

gcloud config set project "$PROJECT_ID"

SECRETS="ANTHROPIC_API_KEY=ANTHROPIC_API_KEY:latest,SLACK_BOT_TOKEN=SLACK_BOT_TOKEN:latest,SLACK_SIGNING_SECRET=SLACK_SIGNING_SECRET:latest,APIFY_API_KEY=APIFY_API_KEY:latest,EXA_API_KEY=EXA_API_KEY:latest"

# The database is attached only once one_time_setup/gcp/cloud_sql_setup.sh has created it (the
# DATABASE_URL secret exists). Until then the bot deploys and runs exactly as before.
DB_FLAGS=()
if gcloud secrets describe DATABASE_URL >/dev/null 2>&1; then
  echo "Database found: attaching Cloud SQL instance gtm-agent-db"
  DB_FLAGS=(--add-cloudsql-instances "${PROJECT_ID}:${REGION}:gtm-agent-db")
  SECRETS="${SECRETS},DATABASE_URL=DATABASE_URL:latest"
else
  echo "No database yet (no DATABASE_URL secret): deploying without one"
fi

# The weekly scorecard's token, once one_time_setup/gcp/scorecard_schedule.sh has created it.
if gcloud secrets describe SCORECARD_TOKEN >/dev/null 2>&1; then
  SECRETS="${SECRETS},SCORECARD_TOKEN=SCORECARD_TOKEN:latest"
fi

# --quiet: never stop to ask a question, so the same command works in GitHub Actions.
# --allow-unauthenticated: Slack must be able to call the URL; the Slack route checks Slack's
#   signature on every request, and there is no other route besides /health.
# --no-cpu-throttling: keep CPU after the 200 response, so the agent run started in the
#   background isn't paused. Billed only while an instance is up; min instances is 0.
# --timeout 900: Slack gets its 200 at once; this only bounds the request itself.
# --set-secrets: Secret Manager values become environment variables in the container.
# DB_FLAGS: --add-cloudsql-instances, when the database exists (see above).
gcloud run deploy "$SERVICE" \
  --quiet \
  --source "$SOURCE_DIR" \
  --region "$REGION" \
  --service-account "$RUNTIME_SA" \
  --allow-unauthenticated \
  --no-cpu-throttling \
  --min-instances 0 \
  --max-instances 2 \
  --cpu 1 \
  --memory 2Gi \
  --timeout 900 \
  --set-env-vars "^|^MODEL=claude-sonnet-5-5|ALLOWED_SLACK_USER_IDS=${ALLOWED_SLACK_USER_IDS:-}|ADMIN_SLACK_USER_IDS=${ADMIN_SLACK_USER_IDS:-}" \
  --set-secrets "$SECRETS" \
  ${DB_FLAGS[@]+"${DB_FLAGS[@]}"}

url=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')
echo
echo "Service URL:        $url"
echo "Health check:       curl $url/health"
echo "Slack request URL:  $url/slack/events"
