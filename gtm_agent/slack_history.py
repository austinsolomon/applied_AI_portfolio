"""Thread memory: give the agent the earlier messages of the Slack thread it's answering.

Every message starts the agent fresh, so without this a follow-up like "only exa, add another 5"
has no idea what "another" refers to. Slack already stores every thread message, survives
restarts, and is exactly what the user sees, so it is the memory; nothing new is stored.

    @gtm-agent only exa, add another 5     (a reply in a thread)
         │
         ▼
    conversations.replies → earlier messages, oldest first
         │
         ▼
    "Conversation so far in this Slack thread:
       user: great i want leads for massage therapists in seattle
       bot: Started a leadgen run … Seattle, WA
       bot: 19 leads for "massage therapists" in Seattle, WA · …
     New message: only exa, add another 5"

Bounded: the last MAX_MESSAGES messages and at most MAX_CHARS characters (oldest dropped first).
Bot tables arrive as their plain-text version, which Slack keeps in each message's `text`.
Needs the bot scopes channels:history, groups:history and im:history; if Slack refuses (e.g. a
missing scope), the run continues without history.
"""

import os
import re
from collections.abc import Awaitable, Callable

import httpx

MAX_MESSAGES = 30
MAX_CHARS = 8_000
MAX_MESSAGE_CHARS = 2_000

MENTION = re.compile(r"<@[A-Z0-9]+>\s*")
# Our own acknowledgement carries no information, so it's left out of the history.
# Matches the current "I'm on it..." and the older "I'm on it...running", with or without "(as repA)".
ACK = re.compile(r"^I'm on it\.\.\.(running)?( \(as \w+\))?$")


async def fetch_replies(channel: str, thread_ts: str) -> list[dict]:
    """All messages in a thread, oldest first, from Slack's conversations.replies."""
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(
            "https://slack.com/api/conversations.replies",
            headers={"Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}"},
            params={"channel": channel, "ts": thread_ts, "limit": 200},
        )
    body = response.json()
    if not body.get("ok"):
        raise RuntimeError(f"conversations.replies failed: {body.get('error')}")
    return body.get("messages", [])


def format_history(messages: list[dict], current_ts: str) -> str:
    """The thread before the current message, as labeled lines, within the size limits."""
    lines = []
    for message in messages:
        if float(message.get("ts", "0")) >= float(current_ts):
            continue  # the current message (and anything after it) isn't history
        text = MENTION.sub("", message.get("text", "")).strip()
        if not text or ACK.match(text):
            continue
        who = "bot" if message.get("bot_id") else "user"
        if len(text) > MAX_MESSAGE_CHARS:
            text = text[:MAX_MESSAGE_CHARS] + " …(cut)"
        lines.append(f"{who}: {text}")
    lines = lines[-MAX_MESSAGES:]
    while lines and sum(len(line) + 1 for line in lines) > MAX_CHARS:
        lines.pop(0)  # drop the oldest until it fits
    return "\n".join(lines)


def with_history(history: str, prompt: str) -> str:
    """The agent's prompt: the earlier conversation, then the new message."""
    if not history:
        return prompt
    return (
        "Conversation so far in this Slack thread (oldest first; \"bot\" is you):\n"
        f"{history}\n\n"
        f"New message: {prompt}"
    )


async def thread_prompt(prompt: str, channel: str, thread_ts: str, current_ts: str,
                        fetch: Callable[[str, str], Awaitable[list[dict]]] = fetch_replies) -> str:
    """The prompt with the thread's history in front, or the prompt unchanged if Slack fails."""
    try:
        messages = await fetch(channel, thread_ts)
    except Exception as error:  # history is a bonus; never block the run on it
        print("Thread history unavailable:", repr(error), flush=True)
        return prompt
    return with_history(format_history(messages, current_ts), prompt)
