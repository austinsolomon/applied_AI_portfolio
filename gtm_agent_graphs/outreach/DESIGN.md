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
- Every row records both the rep the work counts for (`rep_id`) and who really typed or clicked
  (`actor_slack_user_id`). Test reps have `is_test = true` so they can be filtered out later.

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
start(batch_id)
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

- `wait_for_decision` uses LangGraph's `interrupt()`; the graph state is saved by the Postgres
  checkpointer, so a card can wait for hours and survive restarts.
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
version is ever undone and no later draft depends on it. The earlier decision is kept in history
(`draft_decisions.superseded_by`).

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
| Volume | Runs; leads delivered; per source; duplicates merged | `leadgen_runs`, `leads` |
| Usage | Runs with a [Draft outreach] click; leads with an approved draft | `outreach_batches.run_id`; `drafts` → `leads` |
| Quality | Share of leads with an email | `leads.email` |
| Time saved | Leads used × 5 min (successful runs only) | `leads` + `time_baselines` |
| Outcomes | Later | `outcomes` |
| Cost | Apify + Exa + agent tokens | `leadgen_runs.cost_*`, `agent_runs.cost_usd` |

**Outreach**

| Pillar | Metric | Source |
|---|---|---|
| Volume | Drafts shown (not discarded) | `drafts` |
| Usage | Drafts approved, as-is + edited | `drafts.status` |
| Quality | Edit rate, skip rate, edit+skip rate; first-draft success (approved as-is ÷ decided); edit size; by style version | `drafts`, `draft_decisions` |
| Time saved | (5 min − seconds to decide) per approved draft | `draft_decisions` + `time_baselines` |
| Outcomes | Later | `outcomes` |
| Cost | Homepage read + draft + learning | `drafts.cost_usd`, `style_notes.cost_usd` |

Quality uses each draft's **latest** decision (after any Back).

## 8. Data model (Cloud SQL Postgres)

```
reps ──< style_notes
  │
  ├──< agent_runs
  │
  └──< leadgen_runs ──< leads
          │              │
          └──< outreach_batches ──< drafts ──< draft_decisions
                                     │
                                     └──> style_notes (version used;
                                          version learned from it)
time_baselines      outcomes ──> drafts, leads
```

| Table | Columns |
|---|---|
| `reps` | `id`, `slack_user_id` (unique, nullable for simulated reps), `name` (admin / repA / repB), `role` (admin / rep), `is_test`, `created_at` |
| `style_notes` | `id`, `rep_id`, `version` (unique per rep), `notes`, `locked_rules`, `source` (seed / manual / learned / undo), `reason`, `learned_from_draft_id` (unique, nullable), `superseded` (bool), `cost_usd`, `created_at` |
| `agent_runs` | `id`, `rep_id`, `actor_slack_user_id`, `job` (leadgen / outreach / style / question), `channel`, `thread_ts`, `status`, `tokens_in`, `tokens_out`, `cost_usd`, `started_at`, `finished_at` |
| `leadgen_runs` | `id`, `agent_run_id`, `rep_id`, `keyword`, `location`, `sources`, `channel`, `thread_ts`, `apify_count`, `exa_count`, `merged_count`, `cost_apify_usd`, `cost_exa_usd`, `status`, `created_at`, `finished_at` |
| `leads` | `id`, `run_id`, `position`, `source`, `name`, `website`, `email`, `phone`, `address`, `source_url` |
| `outreach_batches` | `id`, `run_id`, `rep_id`, `card_ts`, `total`, `position`, `skipped_no_email`, `status` (active / done), `created_at`, `finished_at` |
| `drafts` | `id`, `batch_id`, `lead_id`, `position`, `style_version_id`, `site_detail`, `subject`, `body`, `status` (drafting / ready / approved / edited / skipped / discarded), `tokens`, `cost_usd`, `created_at`, `decided_at` |
| `draft_decisions` | `id`, `draft_id`, `rep_id`, `actor_slack_user_id`, `action` (approve / edit / skip), `final_subject`, `final_body`, `edit_distance`, `seconds_to_decide`, `superseded_by` (nullable), `created_at` |
| `time_baselines` | `id`, `job`, `manual_minutes`, `effective_from`, `note` (seeded: leadgen 5, outreach 5) |
| `outcomes` | `id`, `draft_id`, `lead_id`, `kind` (replied / meeting_booked / …), `occurred_at`, `source` (empty until sending exists) |

Integrity rules:

- One live draft per lead per batch: unique (`batch_id`, `lead_id`) where `status <> 'discarded'`.
- One live decision per draft: unique (`draft_id`) where `superseded_by IS NULL`.
- One learned version per edited draft: unique `style_notes.learned_from_draft_id`.
- Decisions apply only to a draft in `ready` (or the reopened previous draft after Back), so double
  or late clicks change nothing.
- LangGraph's checkpoint tables are created by its own setup in the same database.

## 9. Safety

- Nothing is emailed in this version.
- A rep can act only on their own batches and drafts (clicker's Slack ID = batch rep).
- Every button handler acknowledges Slack within 3 seconds and does the work in a Cloud Task.

## 10. Build phases

| Phase | Builds | Test in Slack |
|---|---|---|
| 1 · Foundation | Cloud SQL, migrations, `reps` (admin, repA, repB), `agent_runs`, leadgen saving `leadgen_runs` + `leads`, `time_baselines` | A leadgen run creates rows; costs recorded |
| 2 · Style notes | Seed, show, change, lock, undo; `style_notes` versions | "show my style notes", "make my emails shorter" |
| 3 · Outreach graph + card | `/slack/interactions`, [Draft outreach], homepage read, drafts, one-card flow with Approve / Edit / Skip / Back, prefetch, checkpointer | Swipe through a batch; decisions recorded |
| 4 · Learning + scorecard | `learn_style` after each edit, Back undo, weekly admin scorecard | Edit a draft → next draft reflects it; scorecard DM |

## 11. Needed before phase 1

- Cloud SQL instance (≈ $10/month) and its connection secret.
- repA's and repB's Slack user IDs.
