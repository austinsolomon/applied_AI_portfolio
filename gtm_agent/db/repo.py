"""Small functions that write the GTM agent's records. Every one is a no-op without a database.

    Slack message
      → start_run            runs row: job "question", rep, actor, thread
      → agent works
         └ leadgen tool → mark_leadgen     same row becomes job "leadgen" (+ request fields)
            └ graph      → save_leadgen_result   source counts, costs, leads rows
      → finish_run           status, tokens, agent cost

    style notes (style.py)
      → mark_style            the run's job becomes "style" (+ the writing cost)
      → style_versions / add_style_version   read and append style_notes versions

Costs are added, never overwritten: the agent's cost (finish_run) and the providers' cost
(save_leadgen_result) arrive in either order, and runs.cost_usd ends up as their sum.
A database error is logged and swallowed, so recording never breaks a Slack reply.
"""

from decimal import Decimal

from settings import BASELINE_MINUTES

from . import pool


async def _execute(sql: str, args: list, fetch: bool = False):
    if not pool.ready():
        return None
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(sql, args)
            return (await cur.fetchone()) if fetch else None
    except Exception as error:  # recording must never break the reply
        print("Database write failed:", repr(error), flush=True)
        return None


async def start_run(rep: str, actor_slack_user_id: str | None, channel: str | None, thread_ts: str | None,
                    job: str = "question") -> int | None:
    """Create the runs row for one Slack request. Returns its id, or None without a database."""
    row = await _execute(
        """insert into runs (job, rep, actor_slack_user_id, channel, thread_ts)
           values (%s, %s, %s, %s, %s) returning id""",
        [job, rep, actor_slack_user_id, channel, thread_ts], fetch=True)
    return row[0] if row else None


async def finish_run(run_id: int | None, status: str, cost_usd: float = 0, tokens_in: int = 0,
                     tokens_out: int = 0) -> None:
    """Close the run: status, finish time, tokens, and the agent's cost (added to providers' cost)."""
    if run_id is None:
        return
    await _execute(
        """update runs set status = %s, finished_at = now(), cost_usd = cost_usd + %s,
                           tokens_in = tokens_in + %s, tokens_out = tokens_out + %s
           where id = %s""",
        [status, Decimal(str(cost_usd or 0)), tokens_in or 0, tokens_out or 0, run_id])


async def mark_leadgen(run_id: int | None, keyword: str, location: str, sources: list[str]) -> None:
    """The agent handed this request to the leadgen graph: the run's job becomes "leadgen"."""
    if run_id is None:
        return
    await _execute(
        """update runs set job = 'leadgen', keyword = %s, location = %s, sources = %s, baseline_minutes = %s
           where id = %s""",
        [keyword, location, sources, BASELINE_MINUTES["leadgen"], run_id])


async def save_leadgen_result(run_id: int | None, leads: list, costs: list[tuple[str, float]],
                              merged_count: int) -> None:
    """The graph's result: per-source counts and costs on the run, and one leads row per table row."""
    if run_id is None or not pool.ready():
        return
    raw_counts: dict[str, int] = {}
    for lead in leads:
        for source in lead.source.split("+"):
            raw_counts[source] = raw_counts.get(source, 0) + 1
    cost_by_source = {"apify": Decimal(0), "exa": Decimal(0)}
    for source, cost in costs:
        cost_by_source[source] = cost_by_source.get(source, Decimal(0)) + Decimal(str(cost or 0))
    try:
        async with pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    """update runs set apify_count = %s, exa_count = %s, merged_count = %s,
                                       cost_apify_usd = %s, cost_exa_usd = %s,
                                       cost_usd = cost_usd + %s
                       where id = %s""",
                    [raw_counts.get("apify", 0), raw_counts.get("exa", 0), merged_count,
                     cost_by_source["apify"], cost_by_source["exa"],
                     sum(cost_by_source.values()), run_id])
                for position, lead in enumerate(leads, 1):
                    await conn.execute(
                        """insert into leads (run_id, position, source, name, website, email, phone, address)
                           values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                        [run_id, position, lead.source, lead.name, lead.website, lead.email, lead.phone,
                         lead.address])
    except Exception as error:  # recording must never break the reply
        print("Saving leadgen result failed:", repr(error), flush=True)


async def mark_style(run_id: int | None, cost_usd: float = 0) -> None:
    """The request was about style notes: the run's job becomes "style", plus any writing cost."""
    if run_id is None:
        return
    await _execute("update runs set job = 'style', cost_usd = cost_usd + %s where id = %s",
                   [Decimal(str(cost_usd or 0)), run_id])


STYLE_COLUMNS = "id, rep, version, notes, locked_rules, source, reason"


async def style_versions(rep: str) -> list[dict]:
    """Every style_notes version of one rep, oldest first. Empty without a database."""
    if not pool.ready():
        return []
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(
                f"select {STYLE_COLUMNS} from style_notes where rep = %s order by version", [rep])
            names = [c.name for c in cur.description]
            return [dict(zip(names, row)) for row in await cur.fetchall()]
    except Exception as error:  # reading must never break the reply
        print("Reading style notes failed:", repr(error), flush=True)
        return []


async def add_style_version(rep: str, notes: str, locked_rules: str, source: str, reason: str,
                            cost_usd: float = 0) -> dict | None:
    """Append the rep's next version (max + 1). Returns the new row, or None without a database."""
    if not pool.ready():
        return None
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(
                f"""insert into style_notes (rep, version, notes, locked_rules, source, reason, cost_usd)
                    select %s, coalesce(max(version), 0) + 1, %s, %s, %s, %s, %s
                    from style_notes where rep = %s
                    returning {STYLE_COLUMNS}""",
                [rep, notes, locked_rules, source, reason, Decimal(str(cost_usd or 0)), rep])
            names = [c.name for c in cur.description]
            return dict(zip(names, await cur.fetchone()))
    except Exception as error:
        print("Saving style notes failed:", repr(error), flush=True)
        return None


# ---------- outreach (gtm_agent/outreach.py and the outreach graph) ----------

async def _rows(sql: str, args: list) -> list[dict]:
    if not pool.ready():
        return []
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(sql, args)
            names = [c.name for c in cur.description]
            return [dict(zip(names, row)) for row in await cur.fetchall()]
    except Exception as error:
        print("Database read failed:", repr(error), flush=True)
        return []


async def _row(sql: str, args: list) -> dict | None:
    rows = await _rows(sql, args)
    return rows[0] if rows else None


async def leadgen_run(run_id: int) -> dict | None:
    """One leadgen run: who it was for and where it was posted."""
    return await _row("select id, rep, channel, thread_ts from runs where id = %s and job = 'leadgen'", [run_id])


async def latest_leadgen_run(channel: str, thread_ts: str) -> dict | None:
    """The newest leadgen run in a Slack thread that saved leads."""
    return await _row(
        """select r.id, r.rep, r.channel, r.thread_ts from runs r
           where r.job = 'leadgen' and r.channel = %s and r.thread_ts = %s
             and exists (select 1 from leads l where l.run_id = r.id)
           order by r.id desc limit 1""", [channel, thread_ts])


async def run_leads(run_id: int) -> list[dict]:
    """A leadgen run's leads, in table order."""
    return await _rows("select id, position, name, website, email from leads where run_id = %s order by position",
                       [run_id])


async def start_outreach(run_id: int | None, parent_run_id: int, rep: str, actor: str | None, channel: str,
                         thread_ts: str) -> int | None:
    """Make (or turn the agent's request row into) the outreach run. Returns its id."""
    if run_id is None:
        run_id = await start_run(rep, actor, channel, thread_ts, job="outreach")
    if run_id is not None:
        await _execute("update runs set job = 'outreach', parent_run_id = %s, baseline_minutes = %s where id = %s",
                       [parent_run_id, BASELINE_MINUTES["outreach"], run_id])
    return run_id


async def run_info(run_id: int) -> dict | None:
    return await _row("select id, job, rep, channel, thread_ts, card_ts, status from runs where id = %s", [run_id])


async def set_outreach_counts(run_id: int, total_drafts: int, skipped_no_email: int) -> None:
    await _execute("update runs set total_drafts = %s, skipped_no_email = %s where id = %s",
                   [total_drafts, skipped_no_email, run_id])


async def set_card_ts(run_id: int, card_ts: str) -> None:
    await _execute("update runs set card_ts = %s where id = %s", [card_ts, run_id])


async def add_run_cost(run_id: int, cost_usd: float) -> None:
    await _execute("update runs set cost_usd = cost_usd + %s where id = %s", [Decimal(str(cost_usd or 0)), run_id])


async def finish_outreach(run_id: int, status: str) -> None:
    await _execute("update runs set status = %s, finished_at = now() where id = %s", [status, run_id])


DRAFT_COLUMNS = ("id, lead_id, position, style_version, site_detail, subject, first_body, final_subject, "
                 "final_body, decision, revised")


async def save_draft(run_id: int, lead_id: int, position: int, style_version: int, detail: str, subject: str,
                     body: str, cost_usd: float) -> dict | None:
    row = await _row(
        f"""insert into drafts (run_id, lead_id, position, style_version, site_detail, subject, first_body, cost_usd)
            values (%s, %s, %s, %s, %s, %s, %s, %s) returning {DRAFT_COLUMNS}""",
        [run_id, lead_id, position, style_version, detail, subject, body, Decimal(str(cost_usd or 0))])
    if row is not None:
        await add_run_cost(run_id, cost_usd)
    return row


async def get_draft(run_id: int, position: int) -> dict | None:
    return await _row(f"select {DRAFT_COLUMNS} from drafts where run_id = %s and position = %s", [run_id, position])


async def mark_shown(draft_id: int) -> None:
    await _execute("update drafts set shown_at = now() where id = %s", [draft_id])


async def record_decision(draft_id: int, decision: str, final_subject: str | None, final_body: str | None,
                          edit_distance: float) -> None:
    """The rep's decision. Deciding again (after Back) overwrites it and marks the draft revised."""
    await _execute(
        """update drafts set revised = revised or decision is not null, decision = %s, final_subject = %s,
                             final_body = %s, edit_distance = %s, decided_at = now()
           where id = %s""",
        [decision, final_subject, final_body, Decimal(str(round(edit_distance, 4))), draft_id])


async def discard_draft(run_id: int, draft_id: int) -> None:
    """An undecided draft left by Back: deleted (it's redrafted later) and counted."""
    await _execute("delete from drafts where id = %s and decision is null", [draft_id])
    await _execute("update runs set discarded_drafts = discarded_drafts + 1 where id = %s", [run_id])


async def decision_counts(run_id: int) -> dict:
    rows = await _rows("select decision, count(*) as n from drafts where run_id = %s group by decision", [run_id])
    return {row["decision"]: row["n"] for row in rows}


async def add_learned_version(rep: str, notes: str, locked_rules: str, reason: str, draft_id: int,
                              cost_usd: float) -> dict | None:
    """A version learned from one edited draft (one per draft: learned_from_draft_id is unique)."""
    return await _row(
        f"""insert into style_notes (rep, version, notes, locked_rules, source, reason, learned_from_draft_id, cost_usd)
            select %s, coalesce(max(version), 0) + 1, %s, %s, 'learned', %s, %s, %s
            from style_notes where rep = %s
            returning {STYLE_COLUMNS}""",
        [rep, notes, locked_rules, reason, draft_id, Decimal(str(cost_usd or 0)), rep])


async def learned_version(draft_id: int) -> dict | None:
    return await _row(f"select {STYLE_COLUMNS} from style_notes where learned_from_draft_id = %s", [draft_id])


async def supersede_learning(draft_id: int) -> None:
    """Back reopened an edited draft: its learned version no longer counts (a re-edit learns anew)."""
    await _execute("""update style_notes set superseded = true, learned_from_draft_id = null,
                                         reason = coalesce(reason, '') || ' (undone by Back)'
                      where learned_from_draft_id = %s""", [draft_id])


async def learned_count(run_id: int) -> int:
    row = await _row("""select count(*) as n from style_notes s join drafts d on d.id = s.learned_from_draft_id
                        where d.run_id = %s""", [run_id])
    return row["n"] if row else 0


async def draft_by_id(draft_id: int) -> dict | None:
    return await _row(f"select {DRAFT_COLUMNS} from drafts where id = %s", [draft_id])


async def open_outreach(parent_run_id: int, rep: str) -> bool:
    """Is a batch for these leads and this rep still waiting on its cards?"""
    return await _row("""select 1 as open from runs where job = 'outreach' and parent_run_id = %s and rep = %s
                         and status = 'running' and card_ts is not null limit 1""", [parent_run_id, rep]) is not None


async def unreviewed_count(run_id: int) -> int:
    """Drafts approved by "Approve all": decided but never shown on a card."""
    row = await _row("""select count(*) as n from drafts where run_id = %s and decision = 'approved'
                        and shown_at is null""", [run_id])
    return row["n"] if row else 0


async def thread_rep(channel: str, thread_ts: str) -> str | None:
    """The rep of the latest request in a Slack thread, so replies in it keep acting for that rep."""
    row = await _row("select rep from runs where channel = %s and thread_ts = %s order by id desc limit 1",
                     [channel, thread_ts])
    return row["rep"] if row else None


async def batch_drafts(run_id: int) -> list[dict]:
    """Every draft of a batch with its lead, in order: the summary table."""
    return await _rows("""select d.position, l.name, l.email, d.subject, d.final_subject, d.decision,
                                 d.style_version, d.shown_at
                          from drafts d join leads l on l.id = d.lead_id
                          where d.run_id = %s order by d.position""", [run_id])
