#!/usr/bin/env bash
# One-time setup of the weekly scorecard: a Cloud Scheduler job that calls the bot every Monday.
#
# Run once from the repository root, after `gcloud auth login` and after the bot is deployed:
#   PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/gcp/scorecard_schedule.sh
# Optional: TIME_ZONE (default America/Los_Angeles), SCHEDULE (default "41 8 * * 1": Mondays 8:41).
#
# What it does (each step is skipped or updated if already done, so it's safe to run again):
#   1. turns on the Cloud Scheduler API
#   2. creates the SCORECARD_TOKEN secret (a random token, never printed)
#   3. lets the bot read it, and GitHub's deployer see that it exists (so deploys attach it)
#   4. creates or updates the weekly job: POST <service URL>/tasks/scorecard with the token
#
# Afterwards: re-run the latest "GTM agent" deploy so the bot gets the token. The card is DMed to
# ADMIN_SLACK_USER_IDS (GitHub variable), or to ALLOWED_SLACK_USER_IDS if that's not set.
set -euo pipefail

PROJECT_ID=${PROJECT_ID:?set PROJECT_ID, e.g. applied-ai-portfolio}
REGION=${REGION:-us-central1}
TIME_ZONE=${TIME_ZONE:-America/Los_Angeles}
SCHEDULE=${SCHEDULE:-41 8 * * 1}
JOB=gtm-agent-weekly-scorecard
RUNTIME_SA="gtm-agent-runtime@${PROJECT_ID}.iam.gserviceaccount.com"
DEPLOYER_SA="gtm-agent-deployer@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT_ID" >/dev/null

echo "1/4 Enabling the Cloud Scheduler API…"
gcloud services enable cloudscheduler.googleapis.com

echo "2/4 Creating the SCORECARD_TOKEN secret…"
if ! gcloud secrets describe SCORECARD_TOKEN >/dev/null 2>&1; then
  gcloud secrets create SCORECARD_TOKEN --replication-policy=automatic >/dev/null
  openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add SCORECARD_TOKEN --data-file=- >/dev/null
else
  echo "    already exists"
fi

echo "3/4 Letting the bot read it and the deployer see it…"
gcloud secrets add-iam-policy-binding SCORECARD_TOKEN \
  --member="serviceAccount:${RUNTIME_SA}" --role="roles/secretmanager.secretAccessor" >/dev/null
gcloud secrets add-iam-policy-binding SCORECARD_TOKEN \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/secretmanager.viewer" >/dev/null

echo "4/4 Creating the weekly job (${SCHEDULE}, ${TIME_ZONE})…"
url=$(gcloud run services describe gtm-agent --region "$REGION" --format='value(status.url)')
token=$(gcloud secrets versions access latest --secret SCORECARD_TOKEN)
verb=create
gcloud scheduler jobs describe "$JOB" --location "$REGION" >/dev/null 2>&1 && verb=update
headers_flag=--headers
[ "$verb" = update ] && headers_flag=--update-headers
gcloud scheduler jobs "$verb" http "$JOB" --location "$REGION" \
  --schedule "$SCHEDULE" --time-zone "$TIME_ZONE" \
  --uri "${url}/tasks/scorecard" --http-method POST \
  "$headers_flag" "X-Scorecard-Token=${token}" >/dev/null
unset token

echo
echo "Done. Next: re-run the latest \"GTM agent\" deploy so the bot gets the token, then test with:"
echo "  gcloud scheduler jobs run ${JOB} --location ${REGION}"
