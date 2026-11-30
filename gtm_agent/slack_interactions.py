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

Later phases register their own handlers (style notes, outreach cards) with @on_action and
@on_submit. A small built-in test checks the whole path: "@gtm-agent admin interactions test"
posts a message with two buttons (see INTERACTIONS_TEST below and slack_events).

Needs: Interactivity turned on in the Slack app with the request URL
<service URL>/slack/interactions.
"""

import json
import os
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

import slack_api
from slack_events import allowed_user, post_to_slack, verify_slack_signature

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


# ---------- built-in test: "@gtm-agent admin interactions test" ----------

INTERACTIONS_TEST = "interactions test"


def test_blocks() -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": "*Interactions test.* Click a button to check that clicks reach the bot."}},
        {"type": "actions", "elements": [
            {"type": "button", "action_id": "test_click", "text": {"type": "plain_text", "text": "Click me"},
             "style": "primary", "value": "clicked"},
            {"type": "button", "action_id": "test_modal", "text": {"type": "plain_text", "text": "Open a pop-up"},
             "value": "modal"},
        ]},
    ]


@on_action("test_click")
async def handle_test_click(payload: dict, background: BackgroundTasks) -> None:
    """Rewrite the test message in place: proves chat.update on the clicked message works."""
    channel = payload["channel"]["id"]
    ts = payload["message"]["ts"]
    user = payload["user"]["id"]
    background.add_task(slack_api.update_message, channel, ts, f"✓ Button click received from <@{user}>.", [])


@on_action("test_modal")
async def handle_test_modal(payload: dict, background: BackgroundTasks) -> None:
    """Open a pop-up now (within the 3-second window), remembering where to answer."""
    message = payload["message"]
    where = {"channel": payload["channel"]["id"], "thread_ts": message.get("thread_ts") or message["ts"]}
    await slack_api.open_modal(payload["trigger_id"], {
        "type": "modal",
        "callback_id": "test_modal_submit",
        "private_metadata": json.dumps(where),
        "title": {"type": "plain_text", "text": "Interactions test"},
        "submit": {"type": "plain_text", "text": "Send"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [{"type": "input", "block_id": "note",
                    "label": {"type": "plain_text", "text": "Type anything"},
                    "element": {"type": "plain_text_input", "action_id": "text", "multiline": True}}],
    })


@on_submit("test_modal_submit")
async def handle_test_modal_submit(payload: dict, background: BackgroundTasks) -> None:
    """Pop-up submitted: echo the text in the thread. An empty 200 closes the pop-up."""
    where = json.loads(payload["view"].get("private_metadata") or "{}")
    text = payload["view"]["state"]["values"]["note"]["text"]["value"]
    background.add_task(post_to_slack, where["channel"], where["thread_ts"], f"✓ Pop-up received: {text}")
