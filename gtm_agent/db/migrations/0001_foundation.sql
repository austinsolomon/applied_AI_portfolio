-- The GTM agent's 4 tables (gtm_agent_graphs/outreach/DESIGN.md section 8.2).
--
--   runs ──< leads
--    │  └──< drafts >── style_notes (version used)
--    └─ parent_run_id: outreach run → its leadgen run
--
-- Reps (admin, repA, repB) and the time baseline are settings in code, not tables.

-- One row per Slack request or graph run.
create table runs (
    id                  bigserial primary key,
    job                 text not null check (job in ('leadgen', 'outreach', 'style', 'question')),
    rep                 text not null,                  -- admin, repA, repB
    actor_slack_user_id text,                           -- who really typed or clicked
    channel             text,
    thread_ts           text,
    status              text not null default 'running' check (status in ('running', 'succeeded', 'failed')),
    started_at          timestamptz not null default now(),
    finished_at         timestamptz,
    cost_usd            numeric(10, 4) not null default 0,   -- agent tokens + providers
    tokens_in           integer not null default 0,
    tokens_out          integer not null default 0,
    baseline_minutes    numeric(6, 2),                  -- manual-time baseline copied at run time
    langsmith_trace_id  text,                           -- filled from phase 6
    -- leadgen
    keyword             text,
    location            text,
    sources             text[],
    apify_count         integer,
    exa_count           integer,
    merged_count        integer,
    cost_apify_usd      numeric(10, 4),
    cost_exa_usd        numeric(10, 4),
    -- outreach
    parent_run_id       bigint references runs (id),
    card_ts             text,
    total_drafts        integer,
    skipped_no_email    integer,
    discarded_drafts    integer not null default 0
);
create index runs_rep_started on runs (rep, started_at);
create index runs_thread on runs (channel, thread_ts);

-- The rows a leads table showed in Slack, in table order.
create table leads (
    id        bigserial primary key,
    run_id    bigint not null references runs (id) on delete cascade,
    position  integer not null,
    source    text not null,                            -- apify, exa, apify+exa
    name      text not null,
    website   text,
    email     text,
    phone     text,
    address   text,
    unique (run_id, position)
);

-- One draft per lead in an outreach run; the rep's single decision lives on the draft.
create table drafts (
    id             bigserial primary key,
    run_id         bigint not null references runs (id) on delete cascade,
    lead_id        bigint not null references leads (id),
    position       integer not null,
    style_version  integer,
    site_detail    text,
    subject        text not null,
    first_body     text not null,
    final_subject  text,
    final_body     text,
    decision       text check (decision in ('approved', 'edited', 'skipped')),   -- null = waiting
    revised        boolean not null default false,      -- changed via Back
    edit_distance  numeric(5, 4),                       -- 0 (unchanged) to 1
    shown_at       timestamptz,
    decided_at     timestamptz,
    cost_usd       numeric(10, 4) not null default 0,
    created_at     timestamptz not null default now(),
    unique (run_id, lead_id),
    unique (run_id, position)
);
create index drafts_style_version on drafts (style_version);

-- Every version of every rep's style notes.
create table style_notes (
    id                     bigserial primary key,
    rep                    text not null,
    version                integer not null,
    notes                  text not null,
    locked_rules           text not null default '',
    source                 text not null check (source in ('seed', 'manual', 'learned', 'undo')),
    reason                 text,
    learned_from_draft_id  bigint unique references drafts (id),   -- one learned version per edit
    superseded             boolean not null default false,
    cost_usd               numeric(10, 4) not null default 0,
    created_at             timestamptz not null default now(),
    unique (rep, version)
);

-- Per-job views of runs, so each job reads with only its own columns.
create view leadgen_runs as
select id, rep, actor_slack_user_id, channel, thread_ts, status, started_at, finished_at,
       keyword, location, sources, apify_count, exa_count, merged_count,
       cost_apify_usd, cost_exa_usd, cost_usd, baseline_minutes
from runs where job = 'leadgen';

create view outreach_runs as
select id, rep, actor_slack_user_id, channel, thread_ts, status, started_at, finished_at,
       parent_run_id, card_ts, total_drafts, skipped_no_email, discarded_drafts,
       cost_usd, baseline_minutes
from runs where job = 'outreach';
