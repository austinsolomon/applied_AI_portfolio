# Build plan: outreach graph (drafting + learning loop)

How the [outreach design](../../gtm_agent_graphs/outreach/DESIGN.md) gets built: 5 phases, about 9 pull requests, each testable in Slack
before the next starts. Prerequisite: simulated reps (`@gtm-agent repA …`), PR #73.

```
Phase 1  Foundation
 1a  Cloud SQL + schema + migrations
 1b  record agent runs + leadgen runs
         │
Phase 2  Style notes
 2a  /slack/interactions + Slack API helpers
 2b  style tool: seed · show · change · lock · undo
         │
Phase 3  Outreach graph + card
 3a  [Draft outreach] → drafts → first card
 3b  Approve/Edit/Skip/Back + prefetch
         │
Phase 4  Learning + scorecard
 4a  learn_style after edits, Back undo
 4b  weekly scorecard to admin
         │
Phase 5  Hardening
 5   Cloud Tasks for runs and clicks
```

## What you do, by phase

| Phase | You |
|---|---|
| 1a | Run `one_time_setup/gcp/cloud_sql_setup.sh`; merge |
| 1b | Merge; run one leadgen request as repA; check 3 queries |
| 2a | Turn on Interactivity in the Slack app; merge |
| 2b | Merge; seed and change repA's notes |
| 3a, 3b | Merge; swipe through a batch |
| 4a | Merge; edit a draft and watch the next one change |
| 4b | Run the scheduler setup line; merge; read the scorecard |
| 5 | Merge |

---

## Phase 1 · Foundation

Goal: a database every later phase writes to. Measurement starts from the first run.

### 1a · Cloud SQL, schema, migrations

You run once: `one_time_setup/gcp/cloud_sql_setup.sh` (≈ $10/month).

| File | What |
|---|---|
| `one_time_setup/gcp/cloud_sql_setup.sh` (new) | Turns on the Cloud SQL Admin API; creates instance `gtm-agent-db` (Postgres 16, smallest size, `us-central1`), database `gtm_agent`, user `gtm_agent` with a generated password; stores `DATABASE_URL` (Unix-socket form for Cloud Run) in Secret Manager; grants the runtime service account Cloud SQL Client and access to the secret |
| `deploy/deploy.sh` | Only if the `DATABASE_URL` secret exists: `--add-cloudsql-instances` and `DATABASE_URL` in `--set-secrets`. No database means a deploy exactly like today's |
| `gtm_agent/db/migrations/0001_foundation.sql` (new) | All 10 tables from DESIGN.md section 8, plus `drafts.shown_at`, `actor_slack_user_id`, `reps.is_test`; uniqueness rules and indexes. Seeds `time_baselines` (leadgen 5 min, outreach 5 min) and `reps` (admin, repA, repB as test reps) |
| `gtm_agent/db/migrate.py` (new) | `schema_migrations` table; applies new `.sql` files in order at startup; safe to rerun |
| `gtm_agent/db/pool.py` (new) | Shared async Postgres connection pool, opened at startup |
| `gtm_agent/app.py` | Startup: if `DATABASE_URL` is set, migrate and open the pool; otherwise run exactly as today |
| `gtm_agent/requirements.txt` | `psycopg[binary,pool]` |
| `.github/workflows/gtm-agent.yml` | Postgres service container so database tests run on every PR |
| Tests | Migrations apply twice cleanly; seed rows exist; uniqueness rules reject duplicates |

Test: Cloud SQL Studio shows the 10 tables and the 3 reps.

### 1b · Record every run

```
Slack message
  → agent_runs row (rep, actor, job)
  → agent works
     └ leadgen → leadgen_runs + leads
  → agent_runs finished (tokens, cost)
```

| File | What |
|---|---|
| `gtm_agent/db/repo.py` (new) | `rep_by_name`, `start_agent_run`, `finish_agent_run`, `save_leadgen_run`, `save_leads` |
| `gtm_agent/request_context.py` | + `agent_run_id`, `job` (a handoff tool sets it; none = `question`) |
| `gtm_agent/slack_events.py` | Start an `agent_runs` row before the agent runs; finish it with status, tokens and the SDK's reported cost |
| `gtm_agent/gtm_tools.py` | Leadgen handoff sets `job = leadgen` and passes a `save` function to the graph |
| `gtm_agent_graphs/leadgen/graph.py` | New node `save_leads` between `dedupe` and `deliver`: the run (source counts, merged count, Apify and Exa costs) and the deduped leads with table positions. A save failure still posts the table, with a ⚠️ line |
| Tests | Fake pool: run → rows; persona → `rep_id`; Slack user → `actor_slack_user_id` |

Test in Slack: `@gtm-agent repA find dentists in Denver`, then:

```sql
select job, cost_usd from agent_runs order by id desc limit 3;
select apify_count, exa_count, merged_count, cost_apify_usd, cost_exa_usd from leadgen_runs order by id desc limit 1;
select count(*) from leads where run_id = (select max(id) from leadgen_runs);
```

Done when: the run belongs to repA and the leads count matches the Slack table.

---

## Phase 2 · Style notes

Goal: each rep has living, versioned style notes before any drafting.

### 2a · Buttons and pop-ups (`/slack/interactions`)

You do once: Slack app → Interactivity → request URL `<service URL>/slack/interactions`.

| File | What |
|---|---|
| `gtm_agent/slack_interactions.py` (new) | Same signature check as messages; routes `block_actions` and `view_submission` by `action_id` / `callback_id`; answers within 3 seconds |
| `gtm_agent/slack_api.py` (new) | `post`, `update` (`chat.update`), `open_modal` (`views.open`); `post_to_slack` moves here |
| Tests | Signed fake payloads: unknown action, bad signature, wrong user |

Slack rule that shapes this: a pop-up must be opened within 3 seconds of the click (`trigger_id`
expires), so `open_modal` is called directly in the click handler; everything else runs in the
background.

### 2b · Style tool

```
@gtm-agent repA show my style notes
  no notes yet →
   "repA has no style notes yet."
   [Paste emails] [Describe] [Use template]
  has notes →
   v4 · learned · "shorter closings"
   notes …  🔒 locked rules …
   [Edit] [Undo last change]
```

| File | What |
|---|---|
| `gtm_agent/style.py` (new) | `seed(source, text)`, `show`, `change(request)`, `lock(rule)`, `undo`, `save_manual(text)`; every change is a new version |
| `gtm_agent_graphs/outreach/style_template.md` (new) | Starter template: friendly, concise, specific, clear ask |
| `gtm_agent/gtm_tools.py` | New `style(action, text?)` handoff, `job = style` |
| LLM calls | Seed and change: one Claude call returning notes in fixed sections (Tone · Length · Opening · Body · Ask · Sign-off) plus a reason; locked rules passed through untouched |
| Tests | Versions increase; undo copies the previous version; locked rules never change on edits; another rep's notes are never touched |

Test in Slack (as repA): show → seed from a description → "make my emails shorter" →
"lock: sign off with 'Best, A'" → undo → Edit in the pop-up. Each step shows a new version.

---

## Phase 3 · Outreach graph + card

Goal: the swipe flow, with every decision recorded. No learning yet.

### 3a · From the leads table to the first card

```
leads table
 [Draft outreach]  (only when saved)
     │ or "@gtm-agent repA draft outreach"
     ▼
outreach graph (thread_id = batch id)
 load_rep ── no notes → ask to seed
 pick_leads (with email, table order)
 draft_next → show_card
```

| File | What |
|---|---|
| `gtm_agent_graphs/leadgen/deliver.py` | Adds the [Draft outreach] button (value = run ID) when the run was saved |
| `gtm_agent_graphs/outreach/graph.py` (new) | State: batch, rep, leads, position, current and prefetched draft IDs; nodes from DESIGN.md 5.1 |
| `gtm_agent_graphs/outreach/site.py` (new) | Homepage fetch (5 s timeout), HTML stripped, ≈ 4,000 characters; reuses Exa page text when present |
| `gtm_agent_graphs/outreach/draft.py` (new) | One Claude call: style notes + locked rules + lead + homepage text → `{detail, subject, body}` |
| `gtm_agent_graphs/outreach/card.py` (new) | Card blocks: "Draft N of M", lead line, detail, subject, body, buttons, previous decision |
| `gtm_agent/gtm_tools.py` | New `outreach(run_id?)` handoff (default: latest run in this thread), `job = outreach` |
| Checkpointer | `langgraph-checkpoint-postgres`; its tables created at startup; the graph pauses at `wait_for_decision` with `interrupt()` |
| Tests | 9 of 16 leads picked; no notes → ask to seed; card layout; drafts saved with `style_version_id` |

### 3b · Decisions, Back, prefetch

```
click → /slack/interactions
  check: clicker owns the batch
         (admin may act for test reps)
  approve / skip → record → resume
  edit → open pop-up (within 3 s)
         submit → record → resume
  back → reopen previous (one step)
resume graph with Command(resume=…)
  → card updates to the next draft
```

| What | How |
|---|---|
| One action per draft | Decision applies only if the draft is still `ready`, checked in the same SQL update; double clicks do nothing |
| Seconds to decide | `decided_at − shown_at` |
| Edit size | Character-level difference between first and final body, 0–1 (`difflib`) |
| Prefetch | After a card is shown, lead N+1 is drafted in the background with the current notes; on Edit it's marked `discarded` and redrafted |
| Back | Previous decision → `superseded_by`; current draft → `discarded`; previous card reopens |
| Concurrency | Per-batch row lock (`SELECT … FOR UPDATE`) so a click and a prefetch never write the same batch at once |
| Tests | Approve, Edit, Skip and Back paths; double click; wrong user; prefetch discarded after an edit; pause/resume survives a restart (state reloads from Postgres) |

**Check when implementing: button placement.** Requested layout: **← Back bottom-left**,
**Approve · Edit · Skip bottom-right**:

```
┌ Draft 3 of 9 ───────────────────────────┐
│ …                                       │
│ [← Back]          [Approve] [Edit] [Skip]│
└─────────────────────────────────────────┘
```

Slack's `actions` block lays buttons out left to right with no right-align option, so try in this
order and keep the first that renders well on desktop and mobile:

1. One `actions` row ordered Back, Approve, Edit, Skip (Back is leftmost; the three main buttons
   follow it, not flush right).
2. A `section` block whose text is the progress line ("Draft 3 of 9") with **Back as its
   accessory**: accessories sit on the right, so this puts Back top-right; compare it with option 1.
3. Two rows: Approve / Edit / Skip, then a separate row with Back underneath.

Check it in Block Kit Builder first, then in the Slack app on desktop and phone. Approve stays the
`primary` (green) style.

Test in Slack: `repA find massage therapists in Seattle` → [Draft outreach] → swipe every card,
using each button at least once including Back → "Done: …" summary; counts in `drafts` and
`draft_decisions` match.

---

## Phase 4 · Learning + scorecard

### 4a · Learning after every edit

```
edit recorded
  → learn_style (1 Claude call)
     notes vN + first + final
     → vN+1, reason, learned_from_draft_id
  → next lead drafted with vN+1
Back over an edited card
  → its learned version marked superseded
  → the new decision may learn again from vN
```

| File | What |
|---|---|
| `gtm_agent_graphs/outreach/learn.py` (new) | Learning prompt (DESIGN.md 5.2): locked rules verbatim, style not facts, small changes |
| `gtm_agent_graphs/outreach/graph.py` | `record_decision → learn_style` on edit; Back undo |
| Tests | One learned version per edit (database rule); locked rules unchanged; lead facts never copied into notes; Back after an edit supersedes the version |

Test in Slack: edit card 2 to shorten the closing → card 3's draft has the shorter closing →
"show my style notes" lists the learned version and its reason.

### 4b · Scorecard

| File | What |
|---|---|
| `gtm_agent/db/migrations/0002_scorecard_views.sql` | Views per job × pillar (DESIGN.md section 7) |
| `gtm_agent/scorecard.py` (new) | Builds the weekly message per rep (layout in DESIGN.md 7.1) |
| On demand | `@gtm-agent admin scorecard` (admin only) |
| Weekly | Cloud Scheduler → `/tasks/scorecard` Monday mornings, authenticated with Google's signed (OIDC) token; you run a one-line scheduler setup |
| Tests | Views return the right numbers from seeded rows; edit + skip rate; time saved counts only approved drafts |

---

## Phase 5 · Hardening

| What | Why |
|---|---|
| Cloud Tasks queue + `/tasks/run_graph` | Graph runs and click handling survive restarts and retry, instead of in-process background tasks |
| Retries and alerts | A failed task posts in the thread; repeated failures DM the admin |
| Optional: LangSmith tracing | Step-by-step traces and cost per run alongside the database |
