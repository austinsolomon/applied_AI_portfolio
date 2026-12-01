"""The weekly scorecard (scorecard.py): numbers from a seeded Postgres, the card, the token-guarded
endpoint, and the admin-only tool."""

import asyncio
import json
import os

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import scorecard
from db import pool, repo
from db.migrate import migrate
from gtm_tools import create_scorecard_tool
from leadgen.schema import Lead
from request_context import actor, slack_thread

URL = os.environ.get("TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def db(monkeypatch):
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade; create schema public")
    migrate(URL)
    monkeypatch.setenv("DATABASE_URL", URL)
    with psycopg.connect(URL, autocommit=True) as conn:
        yield conn


def with_pool(flow):
    async def run():
        await pool.open_pool()
        try:
            return await flow()
        finally:
            await pool.close_pool()
    return asyncio.run(run())


async def seed() -> None:
    leadgen = await repo.start_run("repA", "U1", "C1", "1.0")
    await repo.mark_leadgen(leadgen, "spas", "Seattle", ["apify"])
    leads = [Lead("apify", f"Spa {n}", email=f"s{n}@x.example") for n in range(4)]
    await repo.save_leadgen_result(leadgen, leads, [("apify", 0.04)], 0)
    await repo.finish_run(leadgen, "succeeded", cost_usd=0.02)
    batch = await repo.start_outreach(None, leadgen, "repA", "U1", "C1", "1.0")
    lead_ids = [row["id"] for row in await repo.run_leads(leadgen)]
    decisions = [("approved", 1, True, 0.0), ("edited", 1, True, 0.4), ("skipped", 2, True, 0.0),
                 ("approved", 2, False, 0.0)]
    for position, (decision, version, shown, distance) in enumerate(decisions):
        draft = await repo.save_draft(batch, lead_ids[position], position, version, "", "S", "B", 0.01)
        if shown:
            await repo.mark_shown(draft["id"])
        await repo.record_decision(draft["id"], decision, "S", "B", distance)
    await repo.add_style_version("repA", "*Tone:* warm", "", "seed", "seed")
    await repo.add_learned_version("repA", "*Tone:* warm, short", "", "shorter", draft["id"] - 2, 0.01)


@needs_db
def test_the_numbers_come_from_the_four_tables_per_rep(db):
    async def flow():
        await seed()
        return await scorecard.gather(7)

    data = with_pool(flow)
    assert list(data["reps"]) == ["admin", "repA", "repB"]  # every rep gets a row
    repa = data["reps"]["repA"]
    assert (repa["leadgen_runs"], repa["batches"], repa["leads"], repa["written"]) == (1, 1, 4, 4)
    assert (repa["reviewed"], repa["approved"], repa["edited"], repa["skipped"], repa["unreviewed"]) == (3, 1, 1, 1, 1)
    assert data["reps"]["admin"] == {} and data["total"]["leads"] == 4
    assert float(repa["lead_minutes"]) == 20 and float(repa["draft_minutes"]) == 20  # 4 leads, 4 drafts × 5 min
    assert [(r["rep"], r["version"], r["reviewed"], r["edited"]) for r in data["learning"]] == [
        ("repA", 1, 2, 1), ("repA", 2, 1, 0)]
    assert data["learned_versions"] == 1


@needs_db
def test_reps_are_rows_and_metrics_are_columns(db):
    async def flow():
        await seed()
        return scorecard.card(await scorecard.gather(7))

    text, main, learning = with_pool(flow)
    rows = [[c["text"] for c in row] for row in main[1]["rows"]]
    assert rows[0][:5] == ["Rep", "Leadgen runs", "Leads", "Outreach batches", "Drafts"]
    assert [r[0] for r in rows[1:]] == ["admin", "repA", "repB", "Total"]
    assert rows[2][1:10] == ["1", "4", "1", "4", "33%", "33%", "33%", "40%", "1"]
    assert rows[1][1:5] == ["0", "0", "0", "0"] and rows[1][5] == "—"  # admin did nothing this week
    assert rows[4][1:5] == ["1", "4", "1", "4"]  # total
    assert "Outcomes: not tracked yet" in main[2]["elements"][0]["text"]
    assert text.startswith("GTM agent scorecard · last 7 days: 4 leads")
    table = learning[-1]  # its own message: one table per Slack message
    assert table["type"] == "table" and [c["text"] for c in table["rows"][1]] == ["repA", "v1", "2", "1", "50%", "40%"]


def test_an_empty_period_still_makes_a_card():
    text, main, learning = scorecard.card({"days": 7, "reps": {"admin": {}}, "total": {}, "learning": []})
    assert "0 leads" in text and main[1]["type"] == "table" and learning[-1]["type"] == "context"


def test_the_weekly_endpoint_needs_the_token(monkeypatch):
    monkeypatch.setenv("SCORECARD_TOKEN", "secret-token")
    app = FastAPI()
    app.include_router(scorecard.router)
    client = TestClient(app)
    assert client.post("/tasks/scorecard").status_code == 403
    assert client.post("/tasks/scorecard", headers={"X-Scorecard-Token": "wrong"}).status_code == 403
    assert client.post("/tasks/scorecard", headers={"X-Scorecard-Token": "secret-token"}).status_code == 503  # no db


def test_admins_get_it_falling_back_to_the_allow_list(monkeypatch):
    monkeypatch.delenv("ADMIN_SLACK_USER_IDS", raising=False)
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U1, U2")
    assert scorecard.admin_ids() == ["U1", "U2"]
    monkeypatch.setenv("ADMIN_SLACK_USER_IDS", "UADMIN")
    assert scorecard.admin_ids() == ["UADMIN"]


def test_the_tool_is_for_admins_only(monkeypatch):
    posted = []

    async def post(channel, thread_ts, text, blocks=None):
        posted.append(text)

    async def flow():
        slack_thread.set(("C1", "1.0"))
        actor.set("U999")
        return await create_scorecard_tool(post=post).handler({})

    monkeypatch.setenv("ADMIN_SLACK_USER_IDS", "UADMIN")
    result = asyncio.run(flow())
    assert "admins only" in result["content"][0]["text"] and posted == []


def test_the_learning_table_keeps_the_latest_versions_per_rep():
    rows = [{"rep": "admin", "version": v, "reviewed": 1, "edited": 0, "edit_size": None} for v in range(1, 8)]
    _, _, learning = scorecard.card({"days": 7, "reps": {}, "total": {}, "learning": rows})
    assert [r[1]["text"] for r in learning[-1]["rows"][1:]] == ["v4", "v5", "v6", "v7"]
