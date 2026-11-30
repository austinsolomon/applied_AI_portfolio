"""The GTM agent's only entry point: a web server that receives Slack messages.

Routes:
  POST /slack/events        Slack's Events API (slack_events.py): check, run the agent, reply in the thread
  POST /slack/interactions  button clicks and pop-up submissions (slack_interactions.py)
  POST /tasks/scorecard     the weekly scorecard DM, called by Cloud Scheduler with a token (scorecard.py)
  GET  /health         ok if the server is up; GitHub Actions checks it after each deploy

There is no web UI and no command line: Slack is the only way in. The URL is public so Slack can
reach it, and the Slack route rejects any request without Slack's signature.

Run (Cloud Run does this from the Dockerfile): python app.py
Needs: ANTHROPIC_API_KEY, SLACK_SIGNING_SECRET, SLACK_BOT_TOKEN (and APIFY_API_KEY for its tool).
Optional: DATABASE_URL. When set, startup applies the migrations and opens the database pool
(db/pool.py); when not, the bot runs without saving anything.
"""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

# Build the agent now, at startup. agent.py creates its sandbox with asyncio.run(), which only
# works before the server's event loop starts; imported later (inside a Slack request) it fails
# with "asyncio.run() cannot be called from a running event loop".
import agent  # noqa: F401
from slack_events import router as slack_router
from slack_interactions import router as interactions_router
import style  # noqa: F401  registers the style card's buttons and pop-ups
import outreach_runner  # noqa: F401  registers the outreach buttons and pop-up
from scorecard import router as scorecard_router

# Cloud Run sets PORT (8080) and needs the server on all interfaces (HOST=0.0.0.0, set in the
# Dockerfile). The defaults keep a local run private to your machine.
PORT = int(os.environ.get("PORT", "8080"))
HOST = os.environ.get("HOST", "127.0.0.1")

from db import pool


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await pool.open_pool()
    yield
    await pool.close_pool()


# docs_url/redoc_url/openapi_url=None: no automatic API pages, so Slack and /health are the only routes.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(slack_router)
app.include_router(interactions_router)
app.include_router(scorecard_router)


@app.get("/health")
async def health():
    """Liveness check: returns ok if the server is up, and whether the database is connected."""
    return {"ok": True, "database": pool.ready()}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT)
