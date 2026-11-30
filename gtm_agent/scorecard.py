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
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse, Response

import slack_api
from db import pool, repo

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


async def gather(days: int = 7) -> dict:
    """Every number on the card for the last `days` days (runs started in that window)."""
    window = "r.started_at >= now() - make_interval(days => %s)"
    volume = await _one(f"""
        select count(*) filter (where r.job = 'leadgen') as leadgen_runs,
               count(*) filter (where r.job = 'outreach') as batches,
               count(*) as requests,
               count(distinct r.rep) as active_reps,
               coalesce(sum(r.cost_usd), 0) as cost,
               coalesce(sum(r.cost_usd) filter (where r.job = 'leadgen'), 0) as leadgen_cost,
               coalesce(sum(r.cost_usd) filter (where r.job = 'outreach'), 0) as outreach_cost
        from runs r where {window}""", days)
    leads = await _one(f"""
        select count(*) as leads, coalesce(sum(r.baseline_minutes), 0) as lead_minutes
        from leads l join runs r on r.id = l.run_id where {window}""", days)
    drafts = await _one(f"""
        select count(*) as written,
               count(*) filter (where d.decision is not null) as decided,
               count(*) filter (where d.shown_at is not null and d.decision is not null) as reviewed,
               count(*) filter (where d.shown_at is not null and d.decision = 'approved') as approved,
               count(*) filter (where d.decision = 'edited') as edited,
               count(*) filter (where d.decision = 'skipped') as skipped,
               count(*) filter (where d.shown_at is null and d.decision = 'approved') as unreviewed,
               count(*) filter (where d.revised) as revised,
               avg(d.edit_distance) filter (where d.decision = 'edited') as edit_size,
               percentile_cont(0.5) within group (order by extract(epoch from d.decided_at - d.shown_at))
                   filter (where d.shown_at is not null and d.decided_at is not null) as median_seconds,
               coalesce(sum(extract(epoch from d.decided_at - d.shown_at))
                   filter (where d.shown_at is not null and d.decided_at is not null), 0) as review_seconds,
               coalesce(sum(r.baseline_minutes) filter (where d.decision is not null), 0) as draft_minutes
        from drafts d join runs r on r.id = d.run_id where {window}""", days)
    discarded = await _one(f"select coalesce(sum(r.discarded_drafts), 0) as n from runs r where {window}", days)
    by_rep = await repo._rows(f"""
        select r.rep, count(*) as requests,
               count(*) filter (where r.job = 'leadgen') as leadgen,
               count(*) filter (where r.job = 'outreach') as outreach,
               count(*) filter (where r.job = 'style') as style
        from runs r where {window} group by r.rep order by r.rep""", [days])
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
    return {"days": days, **volume, **leads, **drafts, "discarded": discarded.get("n", 0), "by_rep": by_rep,
            "learning": learning, "learned_versions": learned.get("n", 0)}


def _num(value) -> float:
    return float(value or 0) if not isinstance(value, Decimal) else float(value)


def _pct(part, whole) -> str:
    return f"{100 * _num(part) / _num(whole):.0f}%" if _num(whole) else "—"


def _money(value) -> str:
    return f"${_num(value):,.2f}"


def _hours(minutes: float) -> str:
    return f"{minutes / 60:.1f} h" if minutes >= 60 else f"{minutes:.0f} min"


def _cell(value) -> dict:
    return {"type": "raw_text", "text": str(value) if value not in (None, "") else "—"}


def _fill_pillars(metrics: list[tuple]) -> list[tuple]:
    """Write the pillar on every row (a blank cell would show as "—"), so each row reads alone."""
    filled, pillar = [], ""
    for name, metric, value in metrics:
        pillar = name or pillar
        filled.append((pillar, metric, value))
    return filled


def card(data: dict) -> tuple[str, list[dict], list[dict]]:
    """(notification text, metrics blocks, learning blocks).

    Slack allows one table per message, so the card is two messages: every pillar and cost as one
    table (Pillar · Metric · Value), then the learning-by-version table.
    """
    leads, decided, reviewed = _num(data.get("leads")), _num(data.get("decided")), _num(data.get("reviewed"))
    saved = _num(data.get("lead_minutes")) + _num(data.get("draft_minutes")) - _num(data.get("review_seconds")) / 60
    good = _num(data.get("approved")) + _num(data.get("edited")) + _num(data.get("unreviewed"))
    title = f"GTM agent scorecard · last {data['days']} days"
    text = (f"{title}: {int(leads)} leads, {int(decided)} drafts decided, {_hours(max(saved, 0))} saved, "
            f"{_money(data.get('cost'))}")
    usage = ", ".join(f"{r['rep']} {r['requests']}" for r in data.get("by_rep", [])) or "—"
    median = data.get("median_seconds")
    metrics = [
        ("Volume", "Leadgen runs", data.get("leadgen_runs", 0)), ("", "Leads sourced", int(leads)),
        ("", "Outreach batches", data.get("batches", 0)), ("", "Drafts written", data.get("written", 0)),
        ("Usage", "Requests", data.get("requests", 0)), ("", "Active reps", data.get("active_reps", 0)),
        ("", "By rep", usage),
        ("Quality", "Approved (reviewed)", f"{data.get('approved', 0)} · {_pct(data.get('approved'), reviewed)}"),
        ("", "Edited", f"{data.get('edited', 0)} · {_pct(data.get('edited'), reviewed)}"),
        ("", "Skipped", f"{data.get('skipped', 0)} · {_pct(data.get('skipped'), reviewed)}"),
        ("", "Avg edit size", f"{_num(data.get('edit_size')):.0%}" if data.get("edit_size") is not None else "—"),
        ("", "Median time to decide", f"{_num(median):.0f} s" if median is not None else "—"),
        ("", "Approved without review", data.get("unreviewed", 0)),
        ("", "Reopened with Back", data.get("revised", 0)), ("", "Drafts discarded", data.get("discarded", 0)),
        ("Time saved", "Saved", _hours(max(saved, 0))),
        ("", "Basis", f"{int(leads)} leads + {int(decided)} drafts × 5 min − review time"),
        ("Outcomes", "Replies / meetings", "Not tracked yet: sending isn't built"),
        ("Cost", "Total", _money(data.get("cost"))),
        ("", "Per lead", _money(_num(data.get("leadgen_cost")) / leads) if leads else "—"),
        ("", "Per approved or edited draft", _money(_num(data.get("outreach_cost")) / good) if good else "—"),
    ]
    main = [{"type": "header", "text": {"type": "plain_text", "text": title}},
            {"type": "table", "rows": [[_cell(h) for h in ("Pillar", "Metric", "Value")]]
             + [[_cell(p), _cell(m), _cell(v)] for p, m, v in _fill_pillars(metrics)],
             "column_settings": [{"align": "left"}, {"align": "left"}, {"align": "right", "is_wrapped": True}]}]
    learning = [{"type": "section", "text": {"type": "mrkdwn", "text": (
        f"*Learning by style version* · {data.get('learned_versions', 0)} learned this period\n"
        "Edits should get rarer and smaller as the notes learn.")}}]
    rows = [[_cell(h) for h in ("Rep", "Style", "Reviewed", "Edited", "Edit rate", "Avg edit size")]]
    for row in data.get("learning", [])[:98]:
        size = row.get("edit_size")
        rows.append([_cell(row["rep"]), _cell(f"v{row['version']}"), _cell(row["reviewed"]), _cell(row["edited"]),
                     _cell(_pct(row["edited"], row["reviewed"])), _cell(f"{_num(size):.0%}" if size is not None else "—")])
    if len(rows) > 1:
        learning.append({"type": "table", "rows": rows})
    else:
        learning.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "No drafts in this period."}]})
    return text, main, learning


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
