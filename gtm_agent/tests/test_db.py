"""Database tests against a real Postgres. Set TEST_DATABASE_URL to run them (CI does);
without it they're skipped. The test database's public schema is wiped before each test."""

import asyncio
import os

import psycopg
import pytest

from db import pool
from db.migrate import migrate, migration_files

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def db():
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade; create schema public")
    with psycopg.connect(URL, autocommit=True) as conn:
        yield conn


def tables(conn):
    rows = conn.execute("""select table_name, table_type from information_schema.tables
                           where table_schema = 'public' order by table_name""").fetchall()
    return {name: kind for name, kind in rows}


def test_migrations_create_the_4_tables_and_2_views(db):
    assert migrate(URL) == [p.name for p in migration_files()]
    assert tables(db) == {
        "drafts": "BASE TABLE", "leads": "BASE TABLE", "runs": "BASE TABLE",
        "schema_migrations": "BASE TABLE", "style_notes": "BASE TABLE",
        "leadgen_runs": "VIEW", "outreach_runs": "VIEW",
    }


def test_migrations_are_safe_to_rerun(db):
    migrate(URL)
    assert migrate(URL) == []


def add_run(conn, job="leadgen", rep="repA", **cols):
    names = ["job", "rep", *cols]
    row = conn.execute(f"insert into runs ({', '.join(names)}) values ({', '.join(['%s'] * len(names))}) returning id",
                       [job, rep, *cols.values()]).fetchone()
    return row[0]


def test_views_split_runs_by_job(db):
    migrate(URL)
    leadgen = add_run(db, keyword="dentists", location="Denver, CO", apify_count=10, exa_count=9, merged_count=2)
    add_run(db, job="outreach", parent_run_id=leadgen, total_drafts=9)
    assert db.execute("select keyword, apify_count from leadgen_runs").fetchall() == [("dentists", 10)]
    assert db.execute("select parent_run_id, total_drafts from outreach_runs").fetchall() == [(leadgen, 9)]


def test_rules_reject_bad_rows(db):
    migrate(URL)
    run = add_run(db)
    lead = db.execute("insert into leads (run_id, position, source, name) values (%s, 1, 'apify', 'A') returning id",
                      [run]).fetchone()[0]
    outreach = add_run(db, job="outreach", parent_run_id=run)
    db.execute("insert into drafts (run_id, lead_id, position, subject, first_body) values (%s, %s, 1, 's', 'b')",
               [outreach, lead])
    db.execute("insert into style_notes (rep, version, notes, source) values ('repA', 1, 'n', 'seed')")

    for bad_sql, args in [
        ("insert into runs (job, rep) values ('typo', 'repA')", []),                                   # unknown job
        ("insert into leads (run_id, position, source, name) values (%s, 1, 'exa', 'B')", [run]),      # same position
        ("insert into drafts (run_id, lead_id, position, subject, first_body) values (%s, %s, 2, 's', 'b')",
         [outreach, lead]),                                                                            # 2nd draft, same lead
        ("update drafts set decision = 'maybe'", []),                                                  # unknown decision
        ("insert into style_notes (rep, version, notes, source) values ('repA', 1, 'n', 'manual')", []),  # same version
        ("insert into style_notes (rep, version, notes, source) values ('repA', 2, 'n', 'guess')", []),   # unknown source
    ]:
        with pytest.raises(psycopg.errors.IntegrityError):
            db.execute(bad_sql, args)


def test_pool_migrates_and_connects(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)

    async def scenario():
        await pool.open_pool()
        try:
            assert pool.ready()
            async with pool.connection() as conn:
                cur = await conn.execute("select count(*) from schema_migrations")
                return (await cur.fetchone())[0]
        finally:
            await pool.close_pool()

    assert asyncio.run(scenario()) == len(migration_files())
    assert not pool.ready()


def test_no_database_url_means_no_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    asyncio.run(pool.open_pool())
    assert not pool.ready()


def test_unreachable_database_keeps_the_bot_running(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1")
    asyncio.run(pool.open_pool())
    assert not pool.ready()
