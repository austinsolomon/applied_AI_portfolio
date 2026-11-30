"""Slack Web API calls beyond posting a message (slack_events.post_to_slack posts).

    post_message    chat.postMessage, returning the new message's ts (to update it later)
    update_message  chat.update   rewrite a posted message in place (the one-card flow)
    open_modal      views.open    open a pop-up; must happen within 3 s of the click (trigger_id)

Every call returns Slack's JSON; a failure is logged, never raised, so a Slack hiccup never
crashes the server.
"""

import os

import httpx


async def call(method: str, payload: dict) -> dict:
    """POST one Slack Web API method with the bot token."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"https://slack.com/api/{method}",
                headers={"Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}"},
                json=payload,
            )
        body = response.json()
    except Exception as error:  # network trouble: log, don't crash
        print(f"Slack {method} failed:", repr(error), flush=True)
        return {"ok": False, "error": type(error).__name__}
    if not body.get("ok"):
        print(f"Slack {method} failed:", body.get("error"), flush=True)
    return body


async def post_message(channel: str, thread_ts: str, text: str, blocks: list[dict]) -> str | None:
    """Post in a thread and return the message's ts, or None if Slack refused."""
    body = await call("chat.postMessage", {"channel": channel, "thread_ts": thread_ts, "text": text,
                                           "blocks": blocks, "unfurl_links": False, "unfurl_media": False})
    return body.get("ts")


async def update_message(channel: str, ts: str, text: str, blocks: list[dict] | None = None) -> dict:
    """Replace a posted message's text (and blocks). `blocks=[]` removes the buttons."""
    payload = {"channel": channel, "ts": ts, "text": text}
    if blocks is not None:
        payload["blocks"] = blocks
    return await call("chat.update", payload)


async def open_modal(trigger_id: str, view: dict) -> dict:
    """Open a pop-up. trigger_id comes from the click and expires after 3 seconds."""
    return await call("views.open", {"trigger_id": trigger_id, "view": view})
