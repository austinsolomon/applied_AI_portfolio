# Applied AI portfolio: GTM agent

AI systems that run go-to-market work end to end for sales and marketing teams, built on Claude.
The design rule throughout: **plain code does everything predictable, and the model makes only
the judgment calls.**

The main project is the **GTM agent**: one Claude Agent SDK "brain" that lives in Slack, works out
what a rep wants, and hands the work to durable LangGraph workflows (one per job). It is live on
Google Cloud Run, records every request and decision in Postgres, and learns each rep's writing
style from their edits.

## What it does today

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
flowchart TB
    S[Slack<br/>messages · buttons · pop-ups] -->|signed requests| API
    CSch[Cloud Scheduler<br/>Mondays] -->|token| API
    subgraph CR[Cloud Run · FastAPI]
        API[/slack/events · /slack/interactions · /tasks/scorecard/]
        API --> AG[GTM agent<br/>Claude Agent SDK<br/>tools: leadgen · outreach · style · scorecard]
        API --> RUN[Outreach runner<br/>clicks → resume graph]
        AG --> LG[leadgen graph<br/>LangGraph]
        AG --> OG[outreach graph<br/>LangGraph]
        RUN --> OG
    end
    LG --> P1[Apify Google Maps · Exa]
    OG --> P2[Lead homepages · Claude]
    LG & OG & AG --> DB[(Cloud SQL Postgres<br/>runs · leads · drafts · style_notes<br/>+ LangGraph checkpoints)]
    OG -->|cards, summary| S
    LG -->|leads table| S
```

**Brain and graphs.** The agent (Claude Agent SDK, Sonnet) decides *which* job a request is and
fills in its inputs. It has one tool per graph, not one per step. The graphs (LangGraph) decide
*how*: fixed steps in plain Python with a few bounded Claude calls (write a draft, learn from an
edit, write style notes). Outside services come into each graph through its config, so tests use
fakes.

### The outreach graph

```
load_rep ── no style notes ──▶ ask the rep to seed them ─▶ END
   ▼
pick_leads (with an email, table order)
   ▼
draft_next (homepage → 1 detail → 1 Claude call)  ◀────────┐
   ▼                                                      │
show_card (post, or update in place)  ◀─────────┐         │
   ▼                                            │         │
wait_for_decision  ⏸ interrupt()                │         │
   ▼  resumed by a Slack click                  │         │
record_decision                                 │         │
   ├─ back ──── previous card reopens ──────────┘         │
   ├─ edit ──▶ learn_style (new style version) ─┐         │
   ├─ approve / skip ───────────────────────────┤         │
   ├─ approve all ─▶ write + approve the rest   │         │
   │                              more leads? ── yes ─────┘
   ▼                                    │ no
summary (totals table + per-draft table) ─▶ END
```

### Data model (4 tables)

```
runs ──< leads
 │  └──< drafts >── style_notes (version used)
 └─ parent_run_id: outreach run → its leadgen run
```

| Table | One row per | Key fields |
|---|---|---|
| `runs` | Slack request or graph run | job (leadgen / outreach / style / question), rep, actor, status, cost, tokens, baseline minutes; per-source counts and costs for leadgen; draft counts for outreach |
| `leads` | Lead in a leads table | source (apify / exa / apify+exa), name, website, email, phone, address |
| `drafts` | Email draft | style version used, homepage detail, first and final text, decision, edit size, shown and decided times, revised after Back, cost |
| `style_notes` | Version of a rep's notes | notes, locked rules, source (seed / manual / learned / undo), reason, the draft it was learned from |

Reps and the time baseline (5 minutes per lead, 5 per email) are settings in code. LangGraph's
own checkpoint tables are used only to resume paused batches.

### How it's measured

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

## Status

| Phase | What | Status |
|---|---|---|
| Leadgen | Slack front door, Apify + Exa in parallel, dedupe, Slack table, rep simulation | ✅ Done |
| 1 · Foundation | Thread memory, Cloud SQL + 4 tables, every request recorded | ✅ Done |
| 2 · Style notes | Slack buttons and pop-ups; seed, show, change, lock, undo, compare, edit | ✅ Done |
| 3 · Outreach cards | Draft cards, Approve / Edit / Skip / Back, Approve all, prefetch, summary tables | ✅ Done |
| 4 · Learning + scorecard | Learn from every edit, Back undoes it; per-rep scorecard, weekly admin DM | ✅ Done |
| 5 · Hardening | Cloud Tasks for clicks, a database lock across instances, retries | Next |
| 6 · LangSmith | One trace per batch; evals on draft quality and on whether learning moves drafts toward the edits | Planned |
| Later | Send email on Approve (Gmail / SendGrid), real rep accounts, CRM write-back | Planned |

Design: [`gtm_agent_graphs/outreach/DESIGN.md`](gtm_agent_graphs/outreach/DESIGN.md) ·
build plan: [`gtm_agent/future_work/outreach_graph_build_plan.md`](gtm_agent/future_work/outreach_graph_build_plan.md).
Each step landed as its own pull request.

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

| Project | What it is |
|---|---|
| [Vercel coding harness](past_builds/vercel_coding_harness/) | A coding-agent harness built twice (Vercel AI SDK and Claude Agent SDK): tool contracts, approval modes, a swappable sandbox, context management, explorer and executor subagents, skills, a tool registry, a web UI. The Python version became the GTM agent's starting point |
| [Vercel filesystem agent](past_builds/vercel_filesystem_agent/) | An agent that answers questions about sales-call transcripts by running bash in a Vercel Sandbox. Deployed on Vercel |
| [Research agent, three frameworks](past_builds/research-agent-three-frameworks/) | A course I wrote: one research agent (does a business take online orders, with cited evidence) in the Claude Agent SDK, Vercel AI SDK and OpenAI SDK |
| [Semi-automated leadgen skills](past_builds/semi-automated-leadgen-skills/) | A course I wrote: source → enrich → qualify → outreach in plain Python plus Claude Code skills, with human review of uncertain cases |
