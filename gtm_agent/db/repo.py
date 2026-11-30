"""Small functions that write the GTM agent's records. Every one is a no-op without a database.

    Slack message
      → start_run            runs row: job "question", rep, actor, thread
      → agent works
         └ leadgen tool → mark_leadgen     same row becomes job "leadgen" (+ request fields)
            └ graph      → save_leadgen_result   source counts, costs, leads rows
      → finish_run           status, tokens, agent cost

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
