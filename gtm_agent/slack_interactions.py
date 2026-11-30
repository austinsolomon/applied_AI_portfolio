"""Slack's second door: button clicks and pop-up submissions (POST /slack/interactions).

    click [Approve] / submit a pop-up
         │
         ▼
    POST /slack/interactions   (form field "payload" = JSON)
         │ check Slack's signature (same as /slack/events)
         │ check the allow list
         ▼
    look up the handler by action_id (buttons) or callback_id (pop-ups)
         │ handler may open a pop-up right away (Slack's 3-second trigger_id)
         │ and queue the slow work in the background
         ▼
    200 to Slack within 3 seconds

Features register their own handlers with @on_action and @on_submit: style notes (style.py) now,
outreach cards in phase 3.

Needs: Interactivity turned on in the Slack app with the request URL
<service URL>/slack/interactions.
"""

import json
import os
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from slack_events import allowed_user, verify_slack_signature

router = APIRouter()

# handler(payload, background) -> optional Response (e.g. pop-up validation errors)
Handler = Callable[[dict, BackgroundTasks], Awaitable[Response | None]]
ACTION_HANDLERS: dict[str, Handler] = {}
SUBMIT_HANDLERS: dict[str, Handler] = {}


def on_action(action_id: str):
    """Register a button handler by its action_id."""
    def register(handler: Handler) -> Handler:
        ACTION_HANDLERS[action_id] = handler
        return handler
    return register


def on_submit(callback_id: str):
    """Register a pop-up submission handler by the view's callback_id."""
    def register(handler: Handler) -> Handler:
        SUBMIT_HANDLERS[callback_id] = handler
        return handler
    return register


@router.post("/slack/interactions")
async def slack_interactions(request: Request, background: BackgroundTasks):
    """Receive one click or pop-up submission: verify it, run its handler, answer within 3 s."""
    body = await request.body()
    if not verify_slack_signature(
        os.environ.get("SLACK_SIGNING_SECRET", ""),
        request.headers.get("X-Slack-Request-Timestamp", ""),
        body,
        request.headers.get("X-Slack-Signature", ""),
    ):
        return Response("invalid signature", status_code=401)

    # Slack sends one form field, payload=<JSON>; parsed with the standard library.
    payload = json.loads(parse_qs(body.decode()).get("payload", ["{}"])[0])
    if not allowed_user(payload.get("user", {}).get("id", "")):
        return Response(status_code=200)

    handler = None
    if payload.get("type") == "block_actions" and payload.get("actions"):
        handler = ACTION_HANDLERS.get(payload["actions"][0].get("action_id", ""))
    elif payload.get("type") == "view_submission":
        handler = SUBMIT_HANDLERS.get(payload.get("view", {}).get("callback_id", ""))
    if handler is None:
        return Response(status_code=200)  # unknown or stale button: nothing to do
    return (await handler(payload, background)) or Response(status_code=200)

