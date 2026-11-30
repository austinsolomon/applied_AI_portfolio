"""Recording runs and leads (db/repo.py) against a real Postgres (TEST_DATABASE_URL), plus the
no-database behavior, which needs nothing."""

import asyncio
import os
from decimal import Decimal

import psycopg
import pytest

from db import pool, repo
from db.migrate import migrate
from leadgen.schema import Lead

URL = os.environ.get("TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


def run_with_pool(coro_fn):
    async def scenario():
        await pool.open_pool()
        try:
            return await coro_fn()
        finally:
            await pool.close_pool()
    return asyncio.run(scenario())


@pytest.fixture
def db(monkeypatch):
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade; create schema public")
    migrate(URL)
    monkeypatch.setenv("DATABASE_URL", URL)
    with psycopg.connect(URL, autocommit=True) as conn:
        yield conn


LEADS = [
    Lead("apify", "Dental 1", "https://d1.com", "(303) 555-0101", "1 Pearl St"),
    Lead("apify+exa", "Dental 2", "https://d2.com", "(303) 555-0102", "2 Pearl St", email="hi@d2.com"),
    Lead("exa", "Smiles", "https://smiles.com", email="a@smiles.com"),
]


@needs_db
def test_a_leadgen_request_is_recorded_end_to_end(db):
    async def flow():
        run = await repo.start_run("repA", "U123", "C1", "111.1")
        await repo.mark_leadgen(run, "dentists", "Denver, CO", ["apify", "exa"])
        await repo.save_leadgen_result(run, LEADS, [("apify", 0.04), ("exa", 0.007)], merged_count=1)
        await repo.finish_run(run, "succeeded", cost_usd=0.02, tokens_in=1200, tokens_out=300)
        return run

    run = run_with_pool(flow)
    row = db.execute("""select job, rep, actor_slack_user_id, status, keyword, location, sources, apify_count,
                               exa_count, merged_count, cost_apify_usd, cost_exa_usd, cost_usd, tokens_in,
                               tokens_out, baseline_minutes, finished_at is not null
                        from runs where id = %s""", [run]).fetchone()
    assert row == ("leadgen", "repA", "U123", "succeeded", "dentists", "Denver, CO", ["apify", "exa"], 2, 2, 1,
                   Decimal("0.0400"), Decimal("0.0070"), Decimal("0.0670"), 1200, 300, Decimal("5.00"), True)
    assert db.execute("select position, source, name, email from leads where run_id = %s order by position",
                      [run]).fetchall() == [(1, "apify", "Dental 1", None), (2, "apify+exa", "Dental 2", "hi@d2.com"),
                                            (3, "exa", "Smiles", "a@smiles.com")]
    assert db.execute("select count(*) from leadgen_runs").fetchone() == (1,)


@needs_db
def test_costs_add_up_whichever_arrives_first(db):
    async def flow():
        run = await repo.start_run("admin", "U1", "C1", "1.0")
        await repo.finish_run(run, "succeeded", cost_usd=0.02)        # agent finishes first
        await repo.save_leadgen_result(run, [], [("exa", 0.01)], 0)   # graph saves later
        return run

    run = run_with_pool(flow)
    assert db.execute("select cost_usd from runs where id = %s", [run]).fetchone() == (Decimal("0.0300"),)


@needs_db
def test_a_question_stays_a_question(db):
    async def flow():
        run = await repo.start_run("admin", "U1", "C1", "1.0")
        await repo.finish_run(run, "failed")
        return run

    run = run_with_pool(flow)
    assert db.execute("select job, status, baseline_minutes from runs where id = %s", [run]).fetchone() == \
        ("question", "failed", None)


def test_without_a_database_everything_is_a_no_op(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    async def flow():
        run = await repo.start_run("admin", "U1", "C1", "1.0")
        await repo.mark_leadgen(run, "x", "y", ["apify"])
        await repo.save_leadgen_result(run, LEADS, [], 0)
        await repo.finish_run(run, "succeeded", 0.01)
        return run

    assert run_with_pool(flow) is None
