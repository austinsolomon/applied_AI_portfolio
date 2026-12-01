"""The weekly scorecard: how the GTM agent did, measured on LangChain's five pillars plus cost.

    Volume        leadgen runs, leads sourced, outreach batches, drafts written
    Usage         requests per rep, active reps
    Quality       approve / edit / skip rate (reviewed drafts), edit size, time to decide,
                  approvals without review, reopened with Back, discarded drafts
    Time saved    baseline minutes (runs.baseline_minutes) × leads and decided drafts,
                  minus the time spent deciding
    Outcomes      not tracked until sending exists
    Cost          total, per lead, per approved or edited draft
    Learning      per rep and style version: drafts, edit rate, edit size; edits should get
                  rarer and smaller as the notes learn

Read-only: every number comes from our 4 tables (runs, leads, drafts, style_notes).

Two ways to get it:
  weekly      Cloud Scheduler POSTs /tasks/scorecard with the X-Scorecard-Token header
              (one_time_setup/gcp/scorecard_schedule.sh); the card is DMed to the admin(s)
  on demand   "@gtm-agent scorecard" (admins only), posted in the thread
"""

import hmac
import os

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse, Response

import slack_api
from db import pool, repo
from settings import REPS

router = APIRouter()


def admin_ids() -> list[str]:
    """Who gets the weekly DM: ADMIN_SLACK_USER_IDS, else the allow list (a one-person team)."""
    for name in ("ADMIN_SLACK_USER_IDS", "ALLOWED_SLACK_USER_IDS"):
        ids = [u.strip() for u in os.environ.get(name, "").split(",") if u.strip()]
        if ids:
            return ids
    return []


async def _one(sql: str, days: int) -> dict:
    return await repo._row(sql, [days]) or {}


REP_COLUMNS = ("leadgen_runs", "leads", "batches", "written", "reviewed", "approved", "edited", "skipped",
               "unreviewed", "revised", "edit_sum", "lead_minutes", "draft_minutes", "review_seconds",
               "cost", "leadgen_cost", "outreach_cost", "requests")


async def gather(days: int = 7) -> dict:
    """Every number on the card for the last `days` days (runs started in that window), per rep."""
    window = "r.started_at >= now() - make_interval(days => %s)"
    runs = await repo._rows(f"""
        select r.rep, count(*) as requests,
               count(*) filter (where r.job = 'leadgen') as leadgen_runs,
               count(*) filter (where r.job = 'outreach') as batches,
               coalesce(sum(r.cost_usd), 0) as cost,
               coalesce(sum(r.cost_usd) filter (where r.job = 'leadgen'), 0) as leadgen_cost,
               coalesce(sum(r.cost_usd) filter (where r.job = 'outreach'), 0) as outreach_cost,
               coalesce(sum(r.discarded_drafts), 0) as discarded
        from runs r where {window} group by r.rep""", [days])
    leads = await repo._rows(f"""
        select r.rep, count(*) as leads, coalesce(sum(r.baseline_minutes), 0) as lead_minutes
        from leads l join runs r on r.id = l.run_id where {window} group by r.rep""", [days])
    drafts = await repo._rows(f"""
        select r.rep, count(*) as written,
               count(*) filter (where d.shown_at is not null and d.decision is not null) as reviewed,
               count(*) filter (where d.shown_at is not null and d.decision = 'approved') as approved,
               count(*) filter (where d.decision = 'edited') as edited,
               count(*) filter (where d.decision = 'skipped') as skipped,
               count(*) filter (where d.shown_at is null and d.decision = 'approved') as unreviewed,
               count(*) filter (where d.revised) as revised,
               coalesce(sum(d.edit_distance) filter (where d.decision = 'edited'), 0) as edit_sum,
               coalesce(sum(extract(epoch from d.decided_at - d.shown_at))
                   filter (where d.shown_at is not null and d.decided_at is not null), 0) as review_seconds,
               coalesce(sum(r.baseline_minutes) filter (where d.decision is not null), 0) as draft_minutes
        from drafts d join runs r on r.id = d.run_id where {window} group by r.rep""", [days])
    median = await _one(f"""
        select percentile_cont(0.5) within group (order by extract(epoch from d.decided_at - d.shown_at))
                   filter (where d.shown_at is not null and d.decided_at is not null) as median_seconds
        from drafts d join runs r on r.id = d.run_id where {window}""", days)
    learning = await repo._rows(f"""
        select r.rep, d.style_version as version,
               count(*) filter (where d.shown_at is not null and d.decision is not null) as reviewed,
               count(*) filter (where d.decision = 'edited') as edited,
               avg(d.edit_distance) filter (where d.decision = 'edited') as edit_size
        from drafts d join runs r on r.id = d.run_id where {window}
        group by r.rep, d.style_version order by r.rep, d.style_version""", [days])
    learned = await _one("""
        select count(*) as n from style_notes s
        where s.source = 'learned' and not s.superseded and s.created_at >= now() - make_interval(days => %s)""", days)

    reps: dict[str, dict] = {rep: {} for rep in REPS}  # every rep gets a row, even with nothing to show
    for rows in (runs, leads, drafts):
        for row in rows:
            reps.setdefault(row["rep"], {}).update({k: v for k, v in row.items() if k != "rep"})
    total = {column: sum(_num(r.get(column)) for r in reps.values()) for column in (*REP_COLUMNS, "discarded")}
    return {"days": days, "reps": reps, "total": total, "median_seconds": median.get("median_seconds"),
            "learning": learning, "learned_versions": learned.get("n", 0)}


def _num(value) -> float:
    return float(value or 0)


def _pct(part, whole) -> str:
    return f"{100 * _num(part) / _num(whole):.0f}%" if _num(whole) else "—"


def _money(value) -> str:
    return f"${_num(value):,.2f}"


def _hours(minutes: float) -> str:
    return f"{minutes / 60:.1f} h" if minutes >= 60 else f"{minutes:.0f} min"


def _cell(value) -> dict:
    return {"type": "raw_text", "text": str(value) if value not in (None, "") else "—"}


def saved_minutes(row: dict) -> float:
    """Baseline minutes for the leads and decided drafts, minus the time spent deciding."""
    return max(_num(row.get("lead_minutes")) + _num(row.get("draft_minutes")) - _num(row.get("review_seconds")) / 60, 0)


HEADER = ("Rep", "Leadgen runs", "Leads", "Outreach batches", "Drafts", "Approved", "Edited", "Skipped",
          "Avg edit", "No review", "Time saved", "Cost")


def rep_row(name: str, row: dict) -> list[dict]:
    """One table row: volume, quality (as % of reviewed drafts), time saved and cost for one rep."""
    reviewed = row.get("reviewed")
    edited = _num(row.get("edited"))
    values = [name, int(_num(row.get("leadgen_runs"))), int(_num(row.get("leads"))), int(_num(row.get("batches"))),
              int(_num(row.get("written"))), _pct(row.get("approved"), reviewed), _pct(edited, reviewed),
              _pct(row.get("skipped"), reviewed), f"{_num(row.get('edit_sum')) / edited:.0%}" if edited else "—",
              int(_num(row.get("unreviewed"))), _hours(saved_minutes(row)), _money(row.get("cost"))]
    return [_cell(v) for v in values]


def card(data: dict) -> tuple[str, list[dict], list[dict]]:
    """(notification text, scorecard blocks, learning blocks).

        Rep    │ Leadgen runs │ Leads │ Outreach batches │ Drafts │ Approved │ … │ Time saved │ Cost
        admin  │ 2            │ 38    │ 2                │ 9      │ 44%      │ … │ 3.1 h      │ $0.31
        repA   │ …
        Total  │ …

    Slack allows one table per message, so the learning-by-version table is a second message.
    """
    total = data.get("total", {})
    title = f"GTM agent scorecard · last {data['days']} days"
    text = (f"{title}: {int(_num(total.get('leads')))} leads, {int(_num(total.get('written')))} drafts, "
            f"{_hours(saved_minutes(total))} saved, {_money(total.get('cost'))}")
    rows = [[_cell(h) for h in HEADER]]
    rows += [rep_row(name, row) for name, row in data.get("reps", {}).items()]
    rows.append(rep_row("Total", total))
    median = data.get("median_seconds")
    notes = (f"Approved / Edited / Skipped are shares of reviewed drafts · No review = approved with Approve all · "
             f"median decision {f'{_num(median):.0f} s' if median is not None else '—'} · "
             f"{int(_num(total.get('revised')))} reopened with Back · {int(_num(total.get('discarded')))} drafts "
             "discarded · time saved = leads + decided drafts × 5 min, minus review time · "
             "Outcomes: not tracked yet (sending isn't built)")
    main = [{"type": "header", "text": {"type": "plain_text", "text": title}},
            {"type": "table", "rows": rows,
             "column_settings": [{"align": "left"}] + [{"align": "right"}] * (len(HEADER) - 1)},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": notes}]}]
    learning = [{"type": "section", "text": {"type": "mrkdwn", "text": (
        f"*Learning by style version* · {data.get('learned_versions', 0)} learned this period\n"
        "Edits should get rarer and smaller as the notes learn.")}}]
    table = [[_cell(h) for h in ("Rep", "Style", "Reviewed", "Edited", "Edit rate", "Avg edit size")]]
    for row in _latest_versions(data.get("learning", []), per_rep=4):
        size = row.get("edit_size")
        table.append([_cell(row["rep"]), _cell(f"v{row['version']}"), _cell(row["reviewed"]), _cell(row["edited"]),
                      _cell(_pct(row["edited"], row["reviewed"])), _cell(f"{_num(size):.0%}" if size is not None else "—")])
    if len(table) > 1:
        learning.append({"type": "table", "rows": table})
    else:
        learning.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "No drafts in this period."}]})
    return text, main, learning


def _latest_versions(rows: list[dict], per_rep: int) -> list[dict]:
    """The last few style versions of each rep, so the table stays short enough to show whole."""
    kept = []
    for rep in dict.fromkeys(r["rep"] for r in rows):
        kept += [r for r in rows if r["rep"] == rep][-per_rep:]
    return kept


async def send_to_admins(days: int = 7) -> list[str]:
    """DM the card to each admin. Returns the user IDs it was sent to."""
    text, main, learning = card(await gather(days))
    sent = []
    for user in admin_ids():
        opened = await slack_api.call("conversations.open", {"users": user})
        channel = (opened.get("channel") or {}).get("id")
        if channel and (await slack_api.call("chat.postMessage", {"channel": channel, "text": text,
                                                                  "blocks": main})).get("ok"):
            await slack_api.call("chat.postMessage", {"channel": channel, "text": "Learning by style version",
                                                      "blocks": learning})
            sent.append(user)
    return sent


@router.post("/tasks/scorecard")
async def weekly_scorecard(request: Request, background: BackgroundTasks):
    """Cloud Scheduler's weekly call. Needs the SCORECARD_TOKEN secret in X-Scorecard-Token."""
    expected = os.environ.get("SCORECARD_TOKEN", "")
    given = request.headers.get("X-Scorecard-Token", "")
    if not expected or not hmac.compare_digest(expected, given):
        return Response("forbidden", status_code=403)
    if not pool.ready():
        return JSONResponse({"ok": False, "error": "no database"}, status_code=503)
    if not admin_ids():
        return JSONResponse({"ok": False, "error": "set ADMIN_SLACK_USER_IDS"}, status_code=400)
    days = int(request.query_params.get("days", "7"))
    background.add_task(send_to_admins, days)
    return JSONResponse({"ok": True, "days": days})
