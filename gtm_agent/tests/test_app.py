"""app.py must build the agent at startup, before the server's event loop starts.

agent.py calls asyncio.run() on import; if the first import happened inside a Slack request,
it would fail with "asyncio.run() cannot be called from a running event loop".
"""

import asyncio
import sys

from fastapi.testclient import TestClient


def test_app_builds_the_agent_at_startup():
    import app

    assert "agent" in sys.modules
    assert app.agent.options is not None


def test_agent_import_inside_a_running_loop_works_once_app_is_loaded():
    import app  # noqa: F401  (loads agent first, as Cloud Run does)

    async def like_run_agent():
        from agent import options  # what slack_events.run_agent does

        return options

    assert asyncio.run(like_run_agent()) is not None


def test_only_slack_and_health_are_served():
    import app

    client = TestClient(app.app)
    assert client.get("/health").json() == {"ok": True, "database": False}
    assert client.post("/slack/events", content=b"{}").status_code == 401
    assert client.get("/docs").status_code == 404
