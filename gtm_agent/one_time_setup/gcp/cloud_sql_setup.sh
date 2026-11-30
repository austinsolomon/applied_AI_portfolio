#!/usr/bin/env bash
# One-time setup of the GTM agent's database: a Cloud SQL Postgres instance (≈ $10/month).
#
# Run once from the repository root, after `gcloud auth login`:
#   PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/gcp/cloud_sql_setup.sh
#
# What it does (each step is skipped if already done, so it's safe to run again):
#   1. turns on the Cloud SQL Admin API
#   2. creates instance gtm-agent-db (Postgres 16, smallest size, daily backups); takes ~5-10 min
#   3. creates database gtm_agent and user gtm_agent with a generated password
#   4. stores the connection string in Secret Manager as DATABASE_URL (never printed)
#   5. lets the bot (runtime service account) connect and read DATABASE_URL
#   6. lets GitHub's deployer see that the database exists, so deploys attach it
#
# The app creates its tables itself on startup (gtm_agent/db/migrations/). Until this script has
# run, deploys skip the database and the bot works exactly as before.
set -euo pipefail

PROJECT_ID=${PROJECT_ID:?set PROJECT_ID, e.g. applied-ai-portfolio}
REGION=${REGION:-us-central1}
INSTANCE=${INSTANCE:-gtm-agent-db}
DATABASE=gtm_agent
DB_USER=gtm_agent
RUNTIME_SA="gtm-agent-runtime@${PROJECT_ID}.iam.gserviceaccount.com"
DEPLOYER_SA="gtm-agent-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
CONNECTION="${PROJECT_ID}:${REGION}:${INSTANCE}"

gcloud config set project "$PROJECT_ID" >/dev/null

echo "1/6 Enabling the Cloud SQL Admin API…"
gcloud services enable sqladmin.googleapis.com

echo "2/6 Creating instance ${INSTANCE} (Postgres 16, db-f1-micro; this takes ~5-10 minutes)…"
if ! gcloud sql instances describe "$INSTANCE" >/dev/null 2>&1; then
  gcloud sql instances create "$INSTANCE" \
    --database-version=POSTGRES_16 \
    --edition=ENTERPRISE \
    --tier=db-f1-micro \
    --region="$REGION" \
    --storage-size=10 \
    --storage-auto-increase \
    --backup-start-time=09:00
else
  echo "    already exists"
fi

echo "3/6 Creating database ${DATABASE} and user ${DB_USER}…"
gcloud sql databases describe "$DATABASE" --instance="$INSTANCE" >/dev/null 2>&1 ||
  gcloud sql databases create "$DATABASE" --instance="$INSTANCE"
# Letters and digits only (hex), so the password is safe inside a URL. (Not `tr </dev/urandom |
# head`: with pipefail, `tr` dies of SIGPIPE when `head` stops reading, which silently ended
# the script here on macOS.)
password=$(openssl rand -hex 24)
users=$(gcloud sql users list --instance="$INSTANCE" --format='value(name)')
if grep -qx "$DB_USER" <<<"$users"; then
  gcloud sql users set-password "$DB_USER" --instance="$INSTANCE" --password="$password" >/dev/null
else
  gcloud sql users create "$DB_USER" --instance="$INSTANCE" --password="$password" >/dev/null
fi

echo "4/6 Storing DATABASE_URL in Secret Manager…"
# Cloud Run reaches Cloud SQL through a Unix socket at /cloudsql/<connection name>.
url="postgresql://${DB_USER}:${password}@/${DATABASE}?host=/cloudsql/${CONNECTION}"
gcloud secrets describe DATABASE_URL >/dev/null 2>&1 ||
  gcloud secrets create DATABASE_URL --replication-policy=automatic >/dev/null
printf '%s' "$url" | gcloud secrets versions add DATABASE_URL --data-file=- >/dev/null
unset password url

echo "5/6 Letting the bot connect and read DATABASE_URL…"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${RUNTIME_SA}" --role="roles/cloudsql.client" --condition=None >/dev/null
gcloud secrets add-iam-policy-binding DATABASE_URL \
  --member="serviceAccount:${RUNTIME_SA}" --role="roles/secretmanager.secretAccessor" >/dev/null

echo "6/6 Letting GitHub's deployer see the database (metadata only, never the password)…"
gcloud secrets add-iam-policy-binding DATABASE_URL \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/secretmanager.viewer" >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/cloudsql.viewer" --condition=None >/dev/null

echo
echo "Done. Instance connection name: ${CONNECTION}"
echo "Next: merge the database PR (or re-run the latest deploy). The bot creates its tables on startup."
