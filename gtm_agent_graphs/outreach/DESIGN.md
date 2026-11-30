# Design: outreach drafting graph + learning loop

Status: agreed design, not built yet. Built in four phases (section 10), each testable in Slack.

## 1. Goal

Turn a leadgen table into one personalized email draft per lead, written in the rep's own style,
reviewed one card at a time in Slack (Approve / Edit / Skip). Every decision is recorded, and every
edit updates the rep's style notes so the next drafts start closer to how they write.

Nothing is emailed in this version. Approve records the decision; an email provider plugs in later.

## 2. Decisions

| Topic | Decision |
|---|---|
| Users | Admin (you), repA, repB. The admin can also act as a rep |
| Trigger | Both: a **[Draft outreach]** button under each leads table, or ask the agent ("draft outreach for these leads") |
| Which leads | Only leads **with an email** |
| Personalization | Read each lead's **homepage** and use one specific detail |
| Card | **One card, in the same thread**, updated in place: "Draft 3 of 9" |
| Buttons | One row, Back leftmost: **[← Back] [Approve] [Edit] [Skip]** (Approve is the primary/green button). Slack can't right-align buttons, so this is the closest to "Back left, the rest right" |
| Edit | One pop-up, one submit. That submit is the final text for that lead |
| Back | **One step**, to the previous card, only while the current card is undecided |
| Send | **None.** Approve = recorded as approved |
| No style notes yet | **Ask the rep to seed** before the first draft |
| Style notes | One living, versioned document per rep. Seed, show, change, lock, undo at any time |
| When learning applies | **After every edit**, once per edited draft, before the next lead is drafted |
| What learning may change | All style (tone, length, structure, openers, calls to action, sign-offs). Never lead facts, never locked rules |
| Drafting order | **Just in time** with a background prefetch of the next draft (section 4) |
| Time baselines | **5 minutes** to source a lead by hand, **5 minutes** to write an email by hand (stored, editable) |
| Outcomes | Table created now, **left empty** until sending exists |
| Weekly scorecard | Slack DM to the **admin only** |

## 2a. Simulating reps (one-person team)

Until repA and repB are real people, the admin acts as them by starting a message with their name:

```
@gtm-agent find dentists in Denver        → admin (default)
@gtm-agent repA find dentists in Denver   → repA
@gtm-agent repB draft outreach            → repB
@gtm-agent admin show my style notes      → admin
```

- Per message: no name means admin. Button clicks belong to the run or batch that created the card,
  so a repA batch stays repA.
- Only admins can switch (`ADMIN_SLACK_USER_IDS`; empty means every allowed user is an admin).
- Every row records both the rep the work counts for (`rep`) and who really typed or clicked
  (`actor_slack_user_id`). The rep list (admin, repA, repB, with Slack IDs once they're real) is a
  setting in code, not a table.

## 3. User experience

Example: 20 leads sourced (10 Google Maps + 10 Exa) → 16 after dedupe → **9 with an email** get
drafts; the 7 without are listed at the end.

```
leads table in the thread
 [Draft outreach]
     │
     ▼
Card 1/9  Lead 1  (style v4)
  [Approve] [Edit] [Skip]
     │ Approve → recorded
     ▼
Card 2/9  Lead 2  (style v4)
     │ Edit → pop-up → submit once
     │      → recorded as edited
     │      → learn: v4 + edit → v5
     ▼
Card 3/9  Lead 3  (style v5)  ← uses the edit
     │ Skip → recorded
     ▼
  …
Card 9/9  Lead 9
     ▼
Done: 5 approved · 3 edited · 1 skipped
      7 leads had no email
```

Rules:

1. **One draft per lead.** Written once, just before its card, with the latest style notes. Never
   regenerated in place.
2. **One action per draft:** Approve, Edit (one submit) or Skip. Then it's final.
3. **Learning runs once per edited draft** and only affects the leads after it. The edited lead
   keeps exactly what the rep submitted.
4. **Back** reopens the previous card while the current one is undecided (section 6).

The card shows: "Draft N of M", the lead (name, website, email), the homepage detail used, the
subject and body, the buttons, and a one-line note of the previous decision ("Lead 2 · edited ✓"):

```
┌ Draft 3 of 9 ──────────────────────┐
│ Lead 2 · edited ✓                  │
│ To: Dreamscape Massage             │
│ dreamscapemassageseattle@…         │
│ Detail: deep-tissue + sports focus │
│ Subject: …                         │
│ Body …                             │
│ [← Back] [Approve] [Edit] [Skip]   │
└────────────────────────────────────┘
```

On card 1, ← Back is hidden (there's no previous card).

## 4. Drafting order and prefetch

```
You read card 3 ─────────────────▶
Background: draft lead 4 (notes v5)

Approve / Skip card 3
  → lead 4 is ready, shown at once
Edit card 3
  → notes become v6
  → prefetched lead-4 draft (v5) is discarded
  → lead 4 is redrafted with v6
  → ≈5–10 s wait on this card only
```

A discarded prefetch was never shown, so it isn't that lead's draft; it's kept with status
`discarded` so we can count how often edits cause a redraft.

## 5. Architecture

```
Slack
  │ messages            │ button clicks, pop-up submits
  ▼                     ▼
/slack/events      /slack/interactions   (new route)
  │                     │
  ▼                     │
agent (SDK)             │
 ├─ leadgen(...)        │
 ├─ outreach(run_id?)   │ ← new handoff
 └─ style tools         │ ← new: show / update / lock / undo
  │                     │
  ▼                     ▼
outreach graph ◀── [Draft outreach], Approve/Edit/Skip/Back
  │
  ▼
Postgres (Cloud SQL): reps, style notes, runs, leads,
                      batches, drafts, decisions, metrics
```

### 5.1 Outreach graph (`gtm_agent_graphs/outreach/`)

```
start(outreach run_id)
     ▼
load_rep ── no style notes ──▶ ask_to_seed ─▶ END
     ▼
pick_leads   (leads with an email, in table order)
     ▼
draft_next   (read homepage → 1 detail → 1 Claude call)
     ▼
show_card    (post or update the single card)
     ▼
wait_for_decision  ⏸ interrupt()
     │ resumed by /slack/interactions with
     │ approve | edit(final) | skip | back
     ▼
record_decision
     ├─ edit  ─▶ learn_style ─┐
     ├─ back  ─▶ reopen_previous (section 6)
     └────────────────────────┤
                              ▼
               more leads? ── yes ─▶ draft_next
                    │ no
                    ▼
                 summary ─▶ END
```

- `wait_for_decision` uses LangGraph's `interrupt()`; the graph state is saved by LangGraph's
  Postgres checkpointer (section 8.3), so a card can wait for hours and survive restarts. The
  outreach run's id is the LangGraph `thread_id`, so one batch = one thread in LangSmith once
  tracing is added (phase 6).
- `/slack/interactions` resumes the graph with `Command(resume={"action": …, "final": …})` through a
  Cloud Task, after answering Slack within 3 seconds.
- The prefetch (section 4) runs `draft_next` for lead N+1 while the graph waits on lead N.

### 5.2 Learning step (`learn_style`)

One Claude call per edited draft, structured output:

- **Input:** current style notes (with locked rules), the first draft, the final draft.
- **Output:** updated notes (same sections, ≤ ~400 words), a one-line reason, a confidence.
- **Rules in the prompt:** keep locked rules verbatim; learn style, not facts (never copy names,
  places or services of that lead); prefer small changes; don't contradict a pattern the notes
  already hold unless the edit clearly reverses it.
- **Result:** a new `style_notes` version with `source = learned` and `learned_from_draft_id`.

### 5.3 Style notes (living document)

| Action | How |
|---|---|
| Seed | Paste past emails, describe the style in words, or pick the starter template (Claude turns any of these into v1) |
| Show | "@gtm-agent show my style notes" |
| Change | "@gtm-agent make my emails shorter" or edit directly in a pop-up |
| Lock | "@gtm-agent lock: always sign off with 'Best, A'" (goes into `locked_rules`) |
| Undo | "@gtm-agent undo my last style change" (new version copying the previous one) |

### 5.4 Thread memory (the brain remembers the thread)

Problem today: every message starts the agent fresh. In a thread, "only exa, add another 5" fails
because the agent never sees the earlier "massage therapists in Seattle, WA" request or the table.

Fix: before each run in a thread, fetch the thread's earlier messages from Slack
(`conversations.replies`) and give them to the agent ahead of the new message:

```
@gtm-agent only exa, add another 5   (in a thread)
     │
     ▼
slack_events: thread_ts present
 → conversations.replies (earlier messages)
 → "Conversation so far:
     you: great i want leads for massage
          therapists in seattle washington
     bot: Started a leadgen run … Seattle, WA
     bot: 19 leads for … (table as text)
    New message: only exa, add another 5"
     │
     ▼
agent → leadgen("massage therapists",
                "Seattle, WA", ["exa"], 5)
```

- Slack is the memory: it already stores every thread message, survives restarts, and is what the
  user sees, so nothing new is stored. (The SDK's own session resume keeps transcripts on the
  container's disk, which Cloud Run can replace or scale out at any time.)
- Bounded: the last ~30 messages, about 8,000 characters; long bot tables are kept as their
  plain-text summary.
- Bot messages are labeled as the bot's, so the agent can tell its earlier answers from the user's.
- Needs Slack scopes `channels:history` and `groups:history` (already has `im:history`); the app
  is reinstalled once.

## 6. Back

```
Card 4 on screen, undecided
  [← Back] → card 3 reopens
     if lead 3 was edited:
       its learned version (v6) → superseded
     lead 4's draft (made with v6) → discarded
  Rep decides lead 3 again:
     edit differently → new version from v5 + new edit
     approve / skip   → notes stay at v5
  Lead 4 is drafted again with the current notes
```

Back is limited to one step and only while the current card is undecided, so at most one learned
version is ever undone and no later draft depends on it. The reopened draft keeps its new decision
and is marked `revised = true`; the superseded learned version stays in `style_notes` with
`superseded = true`.

## 7. Measurement (from LangChain's GTM agent talk)

The talk's framework: classify every agent run by **job**, then measure each job on five pillars,
**volume, usage, quality, time savings, outcomes**, plus cost. A feature isn't ready to deploy until
its row can be measured.

### 7.1 The weekly scorecard (admin DM)

```
Week of Dec 1 · repA
─────────────────────────────────────
LEADGEN
 Volume    3 runs · 52 leads
           (28 apify · 22 exa · 2 merged)
 Usage     2 of 3 runs → Draft outreach
           19 leads → approved draft
 Quality   56% of leads have an email
 Time      ≈ 1.6 h saved
 Outcomes  —  (needs sending)
 Cost      $0.15
─────────────────────────────────────
OUTREACH
 Volume    29 drafts shown
 Usage     23 approved (19 as-is, 4 edited)
 Quality   first-draft success 66%
           edit 14% · skip 21%
           edit+skip 34%
 Time      ≈ 2.3 h saved
           median 41 s to decide
 Outcomes  —  (needs sending)
 Cost      $0.62
─────────────────────────────────────
Style notes: v4 → v8 (4 learned)
First-draft success by version:
 v4 52% · v5 61% · v6 70% · v7 71%
```

### 7.2 Metric definitions

**Leadgen**

| Pillar | Metric | Source |
|---|---|---|
| Volume | Runs; leads delivered; per source; duplicates merged | `runs` (job = leadgen): count, `apify_count`, `exa_count`, `merged_count` |
| Usage | Runs that led to drafting; leads with an approved draft | outreach `runs.parent_run_id`; `drafts` → `leads` |
| Quality | Share of leads with an email | `leads.email` |
| Time saved | Leads used × `baseline_minutes` (successful runs only) | `leads`, `runs.baseline_minutes` |
| Outcomes | Later (needs sending) | `drafts.replied_at`, `meeting_at` (added then) |
| Cost | Apify + Exa + agent tokens | `runs.cost_apify_usd`, `cost_exa_usd`, `cost_usd` |

**Outreach**

| Pillar | Metric | Source |
|---|---|---|
| Volume | Drafts shown | `drafts` |
| Usage | Drafts approved, as-is + edited | `drafts.decision` |
| Quality | Edit rate, skip rate, edit+skip rate; first-draft success (approved as-is ÷ decided); edit size; time to decide; changed via Back | `drafts.decision`, `edit_distance`, `decided_at − shown_at`, `revised` |
| Time saved | (`baseline_minutes` − time to decide) per approved draft | `drafts`, `runs.baseline_minutes` |
| Outcomes | Later (needs sending) | `drafts.replied_at`, `meeting_at` (added then) |
| Cost | Homepage read + draft + learning | `drafts.cost_usd`, `style_notes.cost_usd` |

Quality uses each draft's latest decision (after any Back).

### 7.3 Learning-loop efficacy

Every draft stores the `style_version` it was written with, so the loop is measured by comparing
the outreach quality metrics across versions:

```
repA  version   drafts  first-draft  avg edit
                        success      size
      v4 seed     12      42%        0.31
      v5 learned   9      56%        0.22
      v6 learned  11      64%        0.14
```

| Signal | Learning works if… |
|---|---|
| First-draft success by version | it rises as versions increase |
| Average edit size by version | it falls |
| Repeat fixes | the correction named in a learned version's `reason` stops recurring |
| Learning cost | cost per learned version vs. minutes saved |

The scorecard shows the draft count next to each figure, because two reps produce small, noisy
samples. Later, with more volume, an A/B check (occasionally drafting with the previous version)
can prove the effect rather than show a trend.

### 7.4 LangSmith: quality of agent decisions over time (phase 6)

Added last, once the brain and both graphs (leadgen + outreach) work. The database answers "did the outcome get better?" (volume, usage, quality, time, cost per rep and
job). LangSmith answers "did the agent decide well?" by recording every step as a trace:

| Question | LangSmith shows |
|---|---|
| Did the agent pick the right handoff (leadgen / outreach / style / none)? | Tool calls per agent run |
| Which graph step is slow or expensive? | Latency and tokens per node |
| Why did a draft get skipped or heavily edited? | The draft call's exact inputs (notes version, homepage text) and output |
| Did a prompt change make things worse? | Evaluation datasets built from edited and skipped drafts, rerun after each change |

Every trace carries metadata `rep`, `job`, and `run_id`, so a LangSmith trace and a `runs` row point
to each other.

## 8. Data model (Cloud SQL Postgres)

### 8.1 Where information lives

```
Postgres: our 4 tables          → what happened (metrics, history)
Postgres: LangGraph checkpoints → where a paused graph is (resume)
LangSmith                       → how each step decided (traces)
```

Our 4 tables are the only ones the scorecard reads. The checkpoint tables are LangGraph's own
(created by its setup, never queried by us). LangSmith is an external service.

### 8.2 Our tables

```
runs ──< leads
 │  └──< drafts >── style_notes
 │        (lead)    (version used)
 └─ parent_run_id: outreach run → its leadgen run
```

| Table | Columns |
|---|---|
| `runs` | One row per Slack request or graph run. `id`, `job` (leadgen / outreach / style / question), `rep` (admin / repA / repB), `actor_slack_user_id`, `channel`, `thread_ts`, `status`, `started_at`, `finished_at`, `cost_usd`, `tokens_in`, `tokens_out`, `baseline_minutes`, `langsmith_trace_id` (filled from phase 6). **Leadgen:** `keyword`, `location`, `sources`, `apify_count`, `exa_count`, `merged_count`, `cost_apify_usd`, `cost_exa_usd`. **Outreach:** `parent_run_id`, `card_ts`, `total_drafts`, `skipped_no_email`, `discarded_drafts` |
| `leads` | The rows a leads table showed. `id`, `run_id`, `position`, `source`, `name`, `website`, `email`, `phone`, `address` |
| `drafts` | One per lead in an outreach run. `id`, `run_id`, `lead_id`, `position`, `style_version`, `site_detail`, `subject`, `first_body`, `final_subject`, `final_body`, `decision` (approved / edited / skipped / null = waiting), `revised`, `edit_distance`, `shown_at`, `decided_at`, `cost_usd` |
| `style_notes` | Every version per rep. `id`, `rep`, `version`, `notes`, `locked_rules`, `source` (seed / manual / learned / undo), `reason`, `learned_from_draft_id`, `superseded`, `cost_usd`, `created_at` |

Two saved views, `leadgen_runs` and `outreach_runs`, show only each job's columns.

Settings in code, not tables: the rep list (names, roles, Slack IDs) and the time baseline
(5 minutes per lead, 5 per email). Each run copies the baseline into `runs.baseline_minutes`, so
changing it later doesn't rewrite history.

Added later, not now: `drafts.replied_at` and `drafts.meeting_at` when sending exists (Outcomes).

Integrity rules:

- One draft per lead per outreach run: unique (`run_id`, `lead_id`). A prefetched draft made stale
  by an edit is replaced in place and counted in `runs.discarded_drafts`.
- One decision per draft: a decision is written only while `decision IS NULL` (or for the reopened
  previous draft after Back, which sets `revised = true`), so double or late clicks change nothing.
- One learned version per edited draft: unique `style_notes.learned_from_draft_id`.
- Versions are unique per rep: unique (`rep`, `version`).

### 8.3 LangGraph checkpointer (kept)

The outreach graph pauses at every card (`interrupt()`) and resumes on the click
(`Command(resume=…)`). LangGraph's Postgres checkpointer saves the graph's state at each step in
its own tables in the same database, so a batch can wait for hours, survives restarts, and appears
in LangSmith as one thread per batch. Our tables stay the source of truth for metrics; the
checkpoint tables are only for resuming.

## 9. Safety

- Nothing is emailed in this version.
- A rep can act only on their own batches and drafts (clicker's Slack ID = batch rep).
- Every button handler acknowledges Slack within 3 seconds and does the work in a Cloud Task.

## 10. Build phases

| Phase | Builds | Test in Slack |
|---|---|---|
| 1 · Foundation | **1a** thread memory (Slack thread history given to the agent); **1b** Cloud SQL and migrations for the 4 tables, rep list and baseline settings; **1c** every request saved to `runs`, leadgen saving `leads` | "only exa, add another 5" works in a thread; a leadgen run creates rows with cost |
| 2 · Style notes | `/slack/interactions`; seed, show, change, lock, undo; `style_notes` versions | "show my style notes", "make my emails shorter" |
| 3 · Outreach graph + card | [Draft outreach], homepage read, drafts, one-card flow with Back / Approve / Edit / Skip, prefetch, checkpointer | Swipe through a batch; decisions recorded |
| 4 · Learning + scorecard | `learn_style` after each edit, Back undo, weekly admin scorecard with learning-by-version | Edit a draft → next draft reflects it; scorecard DM |
| 5 · Hardening | Cloud Tasks for graph runs and clicks, retries, alerts | Force a redeploy mid-batch; nothing lost |
| 6 · LangSmith | Tracing for the agent and both graphs (metadata `rep`, `job`, `run_id`; trace id on `runs`); evaluation datasets from edited and skipped drafts | Each request and batch appears as a trace; an eval runs after a prompt change |

## 11. Needed from you, by phase

- Phase 1a: add Slack scopes `channels:history`, `groups:history` and reinstall the app.
- Phase 1b: Cloud SQL instance (≈ $10/month) and its connection secret (setup script).
- Phase 2: turn on Interactivity in the Slack app.
- Phases 4–5: Cloud Scheduler job and Cloud Tasks queue (setup script).
- Phase 6: a LangSmith API key in Secret Manager (`LANGSMITH_API_KEY`).
- repA's and repB's Slack user IDs only when they become real people (until then, simulated).
