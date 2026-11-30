"""Apply the database migrations: numbered .sql files in db/migrations/, in order, each once.

A `schema_migrations` table records which files have run. Runs at app startup (app.py); safe to
run any number of times, and a Postgres advisory lock keeps two starting instances from migrating
at the same moment.
"""

from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
LOCK_ID = 727274  # any constant; identifies this app's migration lock


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def migrate(database_url: str) -> list[str]:
    """Apply every migration not yet applied. Returns the names applied this time."""
    applied_now = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("select pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            conn.execute("""create table if not exists schema_migrations (
                                name text primary key,
                                applied_at timestamptz not null default now())""")
            done = {row[0] for row in conn.execute("select name from schema_migrations")}
            for path in migration_files():
                if path.name in done:
                    continue
                with conn.transaction():  # a file applies completely or not at all
                    conn.execute(path.read_text())
                    conn.execute("insert into schema_migrations (name) values (%s)", (path.name,))
                applied_now.append(path.name)
        finally:
            conn.execute("select pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied_now
