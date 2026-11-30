# One-time setup: GCP, Slack, and GitHub deploys

Done once per project. Day-to-day deploys happen automatically on merge; see
[`../deploy/README.md`](../deploy/README.md).

| Folder | What it set up | File |
|---|---|---|
| `gcp/` | Google Cloud project: APIs, the app's runtime identity, the secrets | `gcp_project_setup.sh` |
| `slack/` | The GTM Agent Slack app | `slack_app_manifest.yaml` |
| `github/` | GitHub Actions deploys with no stored key (deployer identity and trust link) | `github_actions_setup.sh` |

Goal: @mention the agent in Slack (or DM it), and the harness running on Cloud Run answers in
the thread. The harness is unchanged apart from a Slack route; it still answers questions about
its own code, with read, grep, safe-list bash, and its subagents.

```
Slack ──POST /slack/events──► Cloud Run "gtm-agent"
                                verify signature → 200 at once
                                background: run the harness → chat.postMessage in the thread
```

Cost: Cloud Run scales to zero; you pay only while an instance is up after a message (CPU stays
on after the reply so the background run isn't paused). Expect cents per month at portfolio
volume, plus Anthropic usage per message.

## 1. Create the GCP project (once)

In the [Cloud Console](https://console.cloud.google.com/projectcreate):

1. Project name `applied_ai_portfolio`; project ID `applied-ai-portfolio` (add a suffix if it's
   taken; IDs can't contain underscores). Link your existing billing account.
2. Billing → Budgets & alerts → Create budget: scope this project, $20/month, alerts at 50%, 90%,
   100%.

## 2. Create the Slack app (once)

1. https://api.slack.com/apps → **Create New App** → **From an app manifest** → your workspace →
   paste [`slack/slack_app_manifest.yaml`](slack/slack_app_manifest.yaml) → Create.
2. **Install App** → Install to workspace.
3. Keep two values for step 4 (don't paste them anywhere else):
   - **Basic Information → Signing Secret**
   - **OAuth & Permissions → Bot User OAuth Token** (starts with `xoxb-`)

## 3. Sign in to gcloud (once)

```bash
gcloud auth login
```

## 4. Set up APIs, the service account, and secrets (once)

From the repository root:

```bash
PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/gcp/gcp_project_setup.sh
```

It enables Cloud Run, Cloud Build, Artifact Registry, and Secret Manager; creates the
`gtm-agent-runtime` service account; and makes sure five secrets exist, asking for each value
with hidden input: `ANTHROPIC_API_KEY`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`,
`APIFY_API_KEY`, `EXA_API_KEY`. It also lets the runtime service account read each one. If a secret
already has a value (for example, created in the console or copied from another project), press
Enter to keep it. Run it again any time to replace a secret.

To copy existing secrets from another project without displaying them:

```bash
SRC=<source-project-id>; DST=applied-ai-portfolio
for S in ANTHROPIC_API_KEY APIFY_API_KEY BLITZ_API_KEY EXA_API_KEY; do
  gcloud secrets versions access latest --secret="$S" --project="$SRC" \
    | gcloud secrets create "$S" --project="$DST" --replication-policy=automatic --data-file=-
done
```

A copied secret isn't readable by the app until the runtime service account is allowed to read
it (the setup script does this for the five secrets it knows; run it again, or grant one by hand):

```bash
gcloud secrets add-iam-policy-binding APIFY_API_KEY --project=applied-ai-portfolio \
  --member="serviceAccount:gtm-agent-runtime@applied-ai-portfolio.iam.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"
```

Same for `EXA_API_KEY`.

## 4b. Database (Cloud SQL, once)

The bot saves every run, lead, draft and style-notes version in a Cloud SQL Postgres database
(≈ $10/month). Create it once:

```bash
PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/gcp/cloud_sql_setup.sh
```

It turns on the Cloud SQL API, creates instance `gtm-agent-db` (Postgres 16, smallest size, daily
backups; ~5-10 minutes), creates database and user `gtm_agent` with a generated password, stores
the connection string as the `DATABASE_URL` secret (never printed), and grants the bot and
GitHub's deployer the access they need. Safe to run again (it then sets a new password).

The next deploy attaches the database automatically, and the bot creates its tables on startup
(`gtm_agent/db/migrations/`). Check with `curl <service URL>/health`: `"database": true`.
Until the script has run, deploys skip the database and the bot works as before.

## 5. First deploy (by hand, once)

```bash
PROJECT_ID=applied-ai-portfolio gtm_agent/deploy/deploy.sh
```

To limit who can use the agent, add your Slack user ID (Slack profile → ⋮ → Copy member ID):

```bash
ALLOWED_SLACK_USER_IDS=U0123456789 PROJECT_ID=applied-ai-portfolio gtm_agent/deploy/deploy.sh
```

The first deploy builds the image with Cloud Build (a few minutes). It prints the service URL.
Check it:

```bash
curl https://<service-url>/health      # {"ok":true}
```

Cloud Run reserves `/healthz` (and some other paths ending in `z`) and answers them itself with
a Google 404 page, which is why the check is `/health`.

## 6. Point Slack at the service (once)

1. Slack app → **Event Subscriptions** → On → Request URL: `https://<service-url>/slack/events`.
   Slack sends a check; it should turn green ("Verified").
2. **Subscribe to bot events** → add `app_mention` and `message.im` → Save. Reinstall the app if
   Slack asks.

## 7. Try it

- DM the app: "What does this project do?"
- Or invite it to a channel (`/invite @gtm-agent`) and mention it.

It replies "I'm on it...running" in the thread, then the answer.

## Troubleshooting

| Symptom | Check |
|---|---|
| Slack says the URL didn't verify | `curl <url>/health`; the signing secret in Secret Manager matches the app's; logs: `gcloud run services logs read gtm-agent --region us-central1` |
| No reply in Slack | Event subscriptions saved with both events; the app is in the channel; logs show `Slack post failed: …` (e.g. `not_in_channel`, `invalid_auth`) |
| "not on this agent's allow list" | Your member ID is in `ALLOWED_SLACK_USER_IDS` |
| Build fails with a permissions error | Rerun `gcp/gcp_project_setup.sh` (it grants Cloud Build's service account the Cloud Run builder role) |

## Security notes

- The URL is public so Slack can reach it. Every Slack request is checked against the signing
  secret, and the only other route is `/health`.
- Bash runs only safe-list commands (read-only: `ls`, `cat`, `git log`, …). Everything else is
  blocked, because nobody in Slack can approve it.
- The agent works on a throwaway copy of the image's code (`SANDBOX=temp-copy`).
- Secrets live in Secret Manager and reach the container as environment variables.

## Slack buttons and pop-ups (Interactivity, once)

Cards with buttons (style notes, outreach drafts) need Slack's Interactivity:

1. api.slack.com/apps → GTM Agent → **Interactivity & Shortcuts** → turn **On**.
2. Request URL: `<service URL>/slack/interactions` (the service URL from `gcloud run services describe gtm-agent --region us-central1 --format='value(status.url)'`).
3. **Save Changes**.
4. Check it with the real flow: `@gtm-agent repA show my style notes` posts a card with buttons;
   **Describe** opens a pop-up, and saving it posts repA's first style notes.

## Weekly scorecard (once)

The scorecard (volume, usage, quality, time saved, outcomes, cost, learning by style version) can be
asked for any time with `@gtm-agent scorecard` (admins only). To also get it as a DM every Monday:

1. GitHub → Settings → Secrets and variables → Actions → Variables: add `ADMIN_SLACK_USER_IDS` =
   your Slack member ID (Slack → your profile → ⋯ → Copy member ID). Without it the DM goes to
   `ALLOWED_SLACK_USER_IDS`.
2. Run `PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/gcp/scorecard_schedule.sh`
   (Cloud Scheduler job, Mondays 8:41 Pacific; `TIME_ZONE` / `SCHEDULE` change it).
3. Re-run the latest "GTM agent" deploy, so the bot gets the token and the admin ID.
4. Test: `gcloud scheduler jobs run gtm-agent-weekly-scorecard --location us-central1` → DM.

## Automatic deploys from GitHub (after the first manual deploy)

Once this is set up, nobody deploys from a laptop. Merging a pull request that changes
`gtm_agent/` runs the tests and deploys to Cloud Run; test in Slack a few minutes later.

```
PR opened  → GitHub Actions runs the tests (.github/workflows/gtm-agent.yml)
PR merged  → tests again → sign in to Google (Workload Identity Federation) → deploy.sh → health check
```

### One-time setup

1. From the repository root (with `gcloud auth login` done):

   ```bash
   PROJECT_ID=applied-ai-portfolio gtm_agent/one_time_setup/github/github_actions_setup.sh
   ```

   It creates the `gtm-agent-deployer` service account and a Workload Identity pool that trusts
   only this repository's `main` branch, then prints three values.

2. GitHub → this repository → **Settings** → **Secrets and variables** → **Actions** →
   **Variables** tab → **New repository variable**, once for each:
   `GCP_PROJECT_ID`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOYER_SA`
   (and optionally `ALLOWED_SLACK_USER_IDS`). These are not secrets.

3. Add colleagues as collaborators on the repository. They don't need Google Cloud access.

### Day to day

- Open a pull request → the **GTM agent / tests** check runs.
- Merge it → the **GTM agent / deploy to Cloud Run** job runs (GitHub → **Actions** tab to watch).
- When it shows a green check, test in Slack.
- To redeploy without a code change: **Actions** → **GTM agent** → **Run workflow**.
