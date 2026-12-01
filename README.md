# Applied AI portfolio: GTM agent

A GTM agent harness built on the Claude Agent SDK and deployed to Google Cloud Run. Requests come
in through Slack, its LLM entry point: reps ask in plain language, and the agent hands each job to a
LangGraph workflow.

- **What it does:** finds leads (Google Maps + Exa), drafts a personalized email for each, and lets
  a rep approve, edit or skip each draft in Slack. Every edit teaches it the rep's style.
- **How it's built:** one agent with a tool per workflow, behind a FastAPI service on Cloud Run;
  plain Python for the predictable steps, Claude only for judgment, state in Postgres.
- **How it's measured:** a weekly scorecard of volume, usage, quality, time saved and cost per rep.

## Use cases

Built **in order, one at a time**: each use case ships end to end in Slack, measured on the
scorecard, before the next one starts.

| # | Use case | Example | Status |
|---|---|---|---|
| 1 | Lead sourcing and qualifying | "find massage therapists in Seattle" → leads table in Slack | **Live** (Apify + Exa, dedupe). Qualifying with cited evidence ran in the past leadgen pipeline; moving it in next |
| 2 | Outreach, call prep and follow-up | "draft outreach" → one card per lead, Approve / Edit / Skip, learns the rep's style | **Outreach live**; call prep and follow-ups next |
| 3 | PLG new opportunity / expansion from product usage | "which accounts are ready to expand?" | Planned, after 2 |
| 4 | Closed-lost reactivation and churn response | "who should we re-engage this quarter?" | Planned, after 3 |

## What it does today

**Leads in the thread:** Google Maps and Exa run side by side, duplicates are merged, and the
[Draft outreach] button starts a batch.

![Leads table posted in Slack, with the Draft outreach button](gtm_agent/docs/images/slack_leads_table.png)

**One draft card per lead:** written in the rep's style around one detail from the lead's homepage,
then approved, edited or skipped in place.

![Outreach draft card in Slack with Approve, Edit and Skip](gtm_agent/docs/images/slack_draft_card.png)

**Learning from edits:** after one edit, the rep's style notes become v2 ("learned"), with the
reason. The next drafts follow them, and the rep can edit or undo the change.

![Style notes v2, learned from an edit, with Edit and Undo](gtm_agent/docs/images/slack_learned_style_notes.png)

```
@gtm-agent repA find massage therapists in Seattle
   ▼
leads table in the thread: Google Maps + Exa, duplicates merged
   [Draft outreach (9 with email)]
   ▼
one draft card per lead, written in repA's style
from a detail on the lead's homepage
   [← Back] [Approve] [Edit] [Skip] [Approve all (8)]
   ▼  Edit → repA's style notes learn → next draft uses them
summary: approved · edited · skipped · style v4 → v6
   ▼
weekly scorecard DM to the admin: volume, usage, quality,
time saved, cost, and learning by style version
```

| Capability | How it works |
|---|---|
| **Slack is the only way in** | @mention in a channel or a DM to the app. Every request is checked against Slack's signature and an allow list. Follow-ups in a thread read the thread's history ("only exa, add another 5"). |
| **Lead generation** | The `leadgen` LangGraph graph runs Apify Google Maps and Exa web search in parallel, reads email and phone from page text, merges duplicates by email or phone, saves the leads, and posts them as a Slack table. |
| **Outreach drafting** | The `outreach` graph writes one email per lead with an email, using the rep's style notes, their locked rules, and one specific detail read from the lead's homepage. One Slack card per batch, updated in place. |
| **Human in the loop** | Approve, Edit (pop-up), Skip, ← Back (one step, undoes that card's learning), Approve all (with a confirm step). The graph pauses at every card with LangGraph `interrupt()` and resumes on the click; its state is in a Postgres checkpointer, so a batch survives restarts. |
| **Learning from edits** | Each edit triggers one Claude call that updates the rep's style notes (style only, never facts about the lead; locked rules untouched). Every version is kept, so you can show, compare, undo, or edit them by hand. |
| **Speed** | While a card waits, the next draft is written in the background (prefetch). After an edit, the now-outdated prefetch is discarded and rewritten with the new notes. |
| **Multiple reps** | admin, repA, repB. The admin acts as a rep with a prefix (`repB …`), and a thread keeps its rep. Every record stores both the rep and who really typed or clicked. |
| **Measurement** | Every request, lead, draft and decision is recorded. A scorecard (on demand, and as a Monday DM through Cloud Scheduler) covers volume, usage, quality, time saved, outcomes and cost, plus learning by style version. |

## Architecture

```mermaid
flowchart LR
    S[Slack] --> A[GTM agent<br/>Claude Agent SDK<br/>on Cloud Run]
    A --> L[Leadgen graph<br/>LangGraph]
    A --> O[Outreach graph<br/>LangGraph]
    L --> P[Apify · Exa]
    O --> C[Claude · lead homepages]
    L --> DB[(Postgres)]
    O --> DB
```

Slack messages reach the agent, which hands each job to a graph. The graphs post their results
(leads table, draft cards, summary) back into the same Slack thread.

### How it's measured

`@gtm-agent scorecard` in Slack, and a Monday DM to the admin. Live numbers from the first week of
testing:

![Scorecard in Slack: one row per rep, then learning by style version](gtm_agent/docs/images/slack_scorecard.png)

The scorecard follows LangChain's five pillars for agent products, plus cost, with one row per
rep:

| Pillar | Measured as |
|---|---|
| Volume | Leadgen runs, leads sourced, outreach batches, drafts written |
| Usage | Requests per rep, active reps |
| Quality | Approve, edit and skip rates of reviewed drafts; average edit size; time to decide; approvals without review; drafts reopened with Back |
| Time saved | (leads + decided drafts) × 5 minutes, minus the time spent deciding |
| Outcomes | Not tracked yet: sending isn't built |
| Cost | Total, per lead, per approved or edited draft (agent tokens + providers + every Claude call) |
| Learning | Per rep and style version: edit rate and edit size. Edits should get rarer and smaller as the notes learn |

From the first live batches: one learning step cut the average edit from rewriting 40% of an email
to small 2% touch-ups. Drafts cost about $0.013 each, and learning about $0.01 per edit.

## Engineering

| Area | What's in place |
|---|---|
| Deploys | GitHub Actions with Workload Identity Federation (no keys in GitHub). Tests against a Postgres service container, then `gcloud run deploy`, then a health check, on every merge |
| Secrets | Google Secret Manager; the Cloud SQL socket and secrets are attached only once they exist |
| Database | Cloud SQL Postgres 16 with plain SQL migrations applied at startup under an advisory lock. The bot keeps working (without saving) if the database is unreachable |
| Reliability | Slack gets a 200 response within 3 seconds and the work runs in the background. Duplicate Slack events are dropped. Each batch has a lock, and a click counts only if it matches the draft the graph is waiting on (double clicks and old cards do nothing). Every slow action shows a ⏳ acknowledgment |
| Safety | Nothing is emailed (Approve records the decision). Homepage fetches go only to public hosts, with a timeout. Only the admin, or the batch's own rep, can click its buttons |
| Tests | 140+ tests, including end-to-end outreach runs on real Postgres and the real LangGraph checkpointer, with Slack and Claude faked |

## Repository layout

```
gtm_agent/                 the brain: FastAPI app, Claude Agent SDK agent, Slack routes,
                           tools, outreach runner, scorecard, Postgres (db/), deploy + setup
gtm_agent_graphs/leadgen/  leadgen graph: Apify + Exa lanes, dedupe, save, Slack table
gtm_agent_graphs/outreach/ outreach graph: homepage reader, drafter, learner, Slack card
past_builds/               finished projects, each with its own README
```

## Stack

Python 3.13 · Claude Agent SDK · Anthropic SDK (structured outputs) · LangGraph (+ Postgres
checkpointer) · FastAPI · Slack Events API and Block Kit · Apify · Exa · Cloud Run · Cloud SQL
Postgres · Secret Manager · Cloud Scheduler · GitHub Actions · pytest.

## Past builds

### Leadgen pipeline agents (production, now retired)

[`past_builds/leadgen_pipeline_agents/`](past_builds/leadgen_pipeline_agents/): an autonomous
lead-generation pipeline that did a lead-generation operator's job, and ran weekly on Google Cloud
until the GTM agent replaced it.

![Demand gaps tab of the lead-gen dashboard](past_builds/leadgen_pipeline_agents/docs/images/demand_gaps_live.png)

```mermaid
flowchart LR
    D[Demand dashboard] --> G[Find gaps]
    G --> P[Plan + price]
    P --> A{Approve plan + budget<br/>person or weekly policy}
    A --> S[Google Maps via Apify]
    S --> X[Exa company search]
    X --> AG{{Sourcing agent:<br/>new keyword, city or query}}
    AG --> DD[Dedupe vs CRM]
    DD --> E[Paid enrichment only if still missing]
    E --> Q[Qualify: Claude judge<br/>with an exact evidence quote]
    Q --> R{{Review agent:<br/>researches unclear leads}}
    R --> C[(CRM)]
```

- **What it did:** read a demand dashboard and found the markets furthest below their lead goal. It planned and priced the sourcing and got one approval for the plan and budget, from a person or a versioned standing policy. Then it ran unattended: sourcing from Google Maps (Apify) and Exa, dropping leads already in the CRM, enriching contacts only when still missing, qualifying each lead with a quote from its website (checked in code), and writing qualified leads to the CRM.
- **Where the agents decided:** everything with a known sequence was plain Python. Two bounded Claude Agent SDK agents made the only open-ended decisions:
  - **Sourcing agent:** a new Maps keyword or city, or a rewritten Exa query, when sourcing fell short. At most 2 Maps cells and 4 Exa searches, $0.05 of model spend.
  - **Review agent:** extra research on leads the judge marked unclear. 4 calls, $0.03.

  Both limits were enforced by a PreToolUse hook and again inside each tool.
- **Production safeguards:**
  - Every paid call reserved its cost ceiling in Postgres first, and a call with an unknown outcome blocked reruns until reconciled.
  - A stage gate checked the approval and budget before each stage.
  - A job queue used `FOR UPDATE SKIP LOCKED`, with checkpoints and jittered retries.
  - Provider-reported costs went into a ledger, alongside a per-step audit log.
  - Human-labeled judge decisions became eval fixtures.
  - 500+ tests with faked providers, so CI never spent money.
- **Deployment:**
  - Cloud Scheduler started a Cloud Run Job every Friday, and it posted a summary to Slack.
  - Data lived in Neon Postgres, with separate least-privilege roles.
  - Secrets were in Secret Manager.
  - GitHub Actions deployed through Workload Identity Federation after CI passed.
  - A seven-tab Streamlit dashboard showed demand gaps, the live run, the audit log, cost per lead and eval review.
- **Results:** three live runs (Phoenix, Los Angeles, San Diego) qualified 104 independent CFP® planners with cited evidence for **$9.72 in total, about $0.09 per qualified lead**. The scheduled San Diego run found 137 new businesses, qualified 45, and wrote 44 to the CRM for $3.20 of a $5 budget.
- **What carried over:** the GTM agent's leadgen graph keeps its pattern (fixed steps, Apify and Exa side by side, dedupe, cost per source), and moves the approvals and judgment into Slack with a person in the loop.

### Other builds

Each of these was a building block for the GTM harness: the pieces it reuses were worked out here
first.

| Project | What it is · what it contributed |
|---|---|
| [Vercel coding harness](past_builds/vercel_coding_harness/) | A coding-agent harness built twice (Vercel AI SDK and Claude Agent SDK): tool contracts, approval modes, a swappable sandbox, context management, explorer and executor subagents, skills, a tool registry, a web UI. The Python version became the GTM harness's starting point |
| [Vercel filesystem agent](past_builds/vercel_filesystem_agent/) | An agent that answers questions about sales-call transcripts by running bash in a Vercel Sandbox. Deployed on Vercel. Groundwork for call prep and follow-up (use case 2) |
| [Research agent, three frameworks](past_builds/research-agent-three-frameworks/) | One research agent (does a business take online orders, with cited evidence) built in the Claude Agent SDK, Vercel AI SDK and OpenAI SDK. Settled on the Claude Agent SDK for the harness, and the evidence-quoting pattern behind lead qualification |
| [Semi-automated leadgen skills](past_builds/semi-automated-leadgen-skills/) | Source → enrich → qualify → outreach in plain Python plus Claude Code skills, with human review of uncertain cases. The first version of the workflow the GTM harness now runs in Slack, and its rule of plain code for the predictable steps |
