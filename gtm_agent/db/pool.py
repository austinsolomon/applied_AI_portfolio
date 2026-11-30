"""The shared database connection pool, opened at startup when DATABASE_URL is set.

    from db import pool
    if pool.ready():
        async with pool.connection() as conn:
            await conn.execute(...)

No DATABASE_URL (or the database can't be reached): `ready()` is False and the bot keeps working
without saving anything, so a database problem never takes Slack down.

`checkpointer()` is LangGraph's Postgres checkpointer on a second small pool (autocommit, as it
requires). It keeps paused outreach graphs (one per batch) in its own tables, created by its
setup() at startup; our code never queries them.
"""

import asyncio
import os

from psycopg_pool import AsyncConnectionPool

from .migrate import migrate

_pool: AsyncConnectionPool | None = None
_checkpoint_pool: AsyncConnectionPool | None = None
_checkpointer = None


def database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


async def open_pool() -> None:
    """Migrate and open the pool. Logs and carries on without a database if anything fails."""
    global _pool, _checkpoint_pool, _checkpointer
    url = database_url()
    if not url:
        print("Database: DATABASE_URL not set, running without a database", flush=True)
        return
    try:
        applied = await asyncio.to_thread(migrate, url)
        print(f"Database: migrations applied: {applied or 'none (up to date)'}", flush=True)
        _pool = AsyncConnectionPool(url, min_size=1, max_size=5, open=False)
        await _pool.open(wait=True, timeout=20)
        print("Database: connected", flush=True)
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        _checkpoint_pool = AsyncConnectionPool(url, min_size=1, max_size=3, open=False,
                                               kwargs={"autocommit": True, "prepare_threshold": 0})
        await _checkpoint_pool.open(wait=True, timeout=20)
        _checkpointer = AsyncPostgresSaver(_checkpoint_pool)
        await _checkpointer.setup()
    except Exception as error:  # keep Slack working even if the database is down
        print("Database unavailable, running without it:", repr(error), flush=True)
        _pool = _checkpoint_pool = _checkpointer = None


async def close_pool() -> None:
    global _pool, _checkpoint_pool, _checkpointer
    for open_pool_ in (_pool, _checkpoint_pool):
        if open_pool_ is not None:
            await open_pool_.close()
    _pool = _checkpoint_pool = _checkpointer = None


def checkpointer():
    """LangGraph's Postgres checkpointer, or None without a database."""
    return _checkpointer


def ready() -> bool:
    return _pool is not None


def connection():
    """An async connection from the pool (use only when ready())."""
    assert _pool is not None, "database not connected"
    return _pool.connection()
