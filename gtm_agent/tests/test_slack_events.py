"""Tests for the Slack front door, with signed fake Slack requests.

No real Slack, model, or agent: the agent run and the Slack post are replaced with fakes that
record what they were asked to do.
"""

import hashlib
import hmac
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import slack_events

SECRET = "test-signing-secret"


def signed_headers(body: bytes, timestamp: int | None = None, secret: str = SECRET) -> dict:
    ts = str(timestamp if timestamp is not None else int(time.time()))
    signature = "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": signature, "Content-Type": "application/json"}


def mention(text: str = "<@U0BOT> what does this project do?", event_id: str = "Ev1", **extra) -> bytes:
    event = {"type": "app_mention", "user": "U123", "text": text, "channel": "C1", "ts": "111.222", **extra}
    return json.dumps({"type": "event_callback", "event_id": event_id, "event": event}).encode()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    slack_events._seen_event_ids.clear()

    calls = {"posts": [], "prompts": []}

    async def fake_post(channel, thread_ts, text):
        calls["posts"].append((channel, thread_ts, text))

    async def fake_run(prompt):
        calls["prompts"].append(prompt)
        return "It is a coding agent harness."

    monkeypatch.setattr(slack_events, "post_to_slack", fake_post)
    monkeypatch.setattr(slack_events, "run_agent", fake_run)

    app = FastAPI()
    app.include_router(slack_events.router)
    test_client = TestClient(app)
    test_client.calls = calls
    return test_client


def test_url_verification_returns_the_challenge(client):
    body = json.dumps({"type": "url_verification", "challenge": "abc123"}).encode()
    response = client.post("/slack/events", content=body, headers=signed_headers(body))
    assert response.status_code == 200
    assert response.json() == {"challenge": "abc123"}


def test_mention_runs_the_agent_and_replies_in_the_thread(client):
    body = mention()
    response = client.post("/slack/events", content=body, headers=signed_headers(body))
    assert response.status_code == 200
    assert client.calls["prompts"] == ["what does this project do?"]
    assert client.calls["posts"] == [
        ("C1", "111.222", "I'm on it..."),
        ("C1", "111.222", "It is a coding agent harness."),
    ]


def test_reply_stays_in_an_existing_thread(client):
    body = mention(thread_ts="100.000")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert {post[1] for post in client.calls["posts"]} == {"100.000"}


def test_direct_message_is_handled(client):
    event = {"type": "message", "channel_type": "im", "user": "U123", "text": "hello", "channel": "D1", "ts": "1.2"}
    body = json.dumps({"type": "event_callback", "event_id": "EvDM", "event": event}).encode()
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert client.calls["prompts"] == ["hello"]


def test_bad_signature_is_rejected(client):
    body = mention()
    response = client.post("/slack/events", content=body, headers=signed_headers(body, secret="wrong"))
    assert response.status_code == 401
    assert client.calls["prompts"] == []


def test_stale_timestamp_is_rejected(client):
    body = mention()
    response = client.post("/slack/events", content=body, headers=signed_headers(body, timestamp=int(time.time()) - 600))
    assert response.status_code == 401


def test_slack_retry_is_ignored(client):
    body = mention()
    headers = {**signed_headers(body), "X-Slack-Retry-Num": "1"}
    response = client.post("/slack/events", content=body, headers=headers)
    assert response.status_code == 200
    assert client.calls["prompts"] == []


def test_duplicate_event_runs_once(client):
    body = mention(event_id="EvSame")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert len(client.calls["prompts"]) == 1


def test_bot_messages_are_ignored(client):
    body = mention(bot_id="B999")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert client.calls["prompts"] == []


def test_users_off_the_allow_list_get_a_refusal(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U999")
    body = mention()
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert client.calls["prompts"] == []
    assert "allow list" in client.calls["posts"][0][2]


def test_agent_failure_is_reported_in_the_thread(client, monkeypatch):
    async def failing_run(prompt):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(slack_events, "run_agent", failing_run)
    body = mention()
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert "model unavailable" in client.calls["posts"][-1][2]


def test_post_sends_blocks_without_link_previews_and_falls_back_to_text(monkeypatch):
    import asyncio

    sent = []

    async def fake_post_message(payload):
        sent.append(payload)
        return {"ok": "blocks" not in payload, "error": "invalid_blocks"}

    monkeypatch.setattr(slack_events, "_post_message", fake_post_message)
    asyncio.run(slack_events.post_to_slack("C1", "111.1", "summary", blocks=[{"type": "table", "rows": []}]))

    assert len(sent) == 2
    assert sent[0]["blocks"] == [{"type": "table", "rows": []}]
    assert sent[0]["unfurl_links"] is False and sent[0]["unfurl_media"] is False
    assert "blocks" not in sent[1] and sent[1]["text"] == "summary"


# ---------- simulated reps: "@gtm-agent repA …" ----------

@pytest.mark.parametrize("text, expected", [
    ("find dentists in Denver", ("admin", "find dentists in Denver")),
    ("repA find dentists in Denver", ("repA", "find dentists in Denver")),
    ("RepB: draft outreach", ("repB", "draft outreach")),
    ("admin, show my style notes", ("admin", "show my style notes")),
    ("repA", ("repA", "")),
    ("repairs shops in Denver", ("admin", "repairs shops in Denver")),  # "rep…" inside a word isn't a persona
])
def test_split_persona(monkeypatch, text, expected):
    monkeypatch.delenv("ADMIN_SLACK_USER_IDS", raising=False)
    assert slack_events.split_persona(text, "U123") == expected


def test_only_admins_can_act_as_a_rep(monkeypatch):
    monkeypatch.setenv("ADMIN_SLACK_USER_IDS", "UADMIN")
    assert slack_events.split_persona("repA find dentists", "UADMIN") == ("repA", "find dentists")
    assert slack_events.split_persona("repA find dentists", "U999") == ("admin", "repA find dentists")


def test_persona_word_is_stripped_and_set_for_the_run(client, monkeypatch):
    from request_context import persona

    seen = []

    async def fake_run(prompt):
        seen.append((prompt, persona.get()))
        return "done"

    monkeypatch.setattr(slack_events, "run_agent", fake_run)
    body = mention("<@U0BOT> repA find dentists in Denver")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert seen == [("find dentists in Denver", "repA")]
    assert client.calls["posts"][0] == ("C1", "111.222", "I'm on it... (as repA)")


def test_no_persona_word_means_admin(client, monkeypatch):
    from request_context import persona

    seen = []

    async def fake_run(prompt):
        seen.append(persona.get())
        return "done"

    monkeypatch.setattr(slack_events, "run_agent", fake_run)
    body = mention("<@U0BOT> find dentists in Denver", event_id="Ev9")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert seen == ["admin"] and client.calls["posts"][0][2] == "I'm on it..."


def test_persona_word_alone_asks_what_to_do(client):
    body = mention("<@U0BOT> repB", event_id="Ev10")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert client.calls["prompts"] == []
    assert client.calls["posts"] == [("C1", "111.222", "Acting as repB. What should I do?")]


# ---------- thread memory ----------

def test_reply_in_a_thread_gets_the_threads_history(client, monkeypatch):
    seen = []

    async def fake_thread_prompt(prompt, channel, thread_ts, current_ts):
        seen.append((prompt, channel, thread_ts, current_ts))
        return "Conversation so far…\n\nNew message: " + prompt

    monkeypatch.setattr(slack_events, "thread_prompt", fake_thread_prompt)
    body = mention("<@U0BOT> only exa, add another 5", event_id="Ev20", ts="104.0", thread_ts="100.0")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert seen == [("only exa, add another 5", "C1", "100.0", "104.0")]
    assert client.calls["prompts"] == ["Conversation so far…\n\nNew message: only exa, add another 5"]


def test_a_new_message_starts_fresh(client, monkeypatch):
    seen = []

    async def fake_thread_prompt(*args):
        seen.append(args)
        return "should not be used"

    monkeypatch.setattr(slack_events, "thread_prompt", fake_thread_prompt)
    body = mention("<@U0BOT> find dentists in Denver", event_id="Ev21")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert seen == [] and client.calls["prompts"] == ["find dentists in Denver"]


# ---------- recording runs ----------

def test_each_request_is_recorded_with_rep_actor_and_cost(client, monkeypatch):
    from request_context import run_usage

    calls = []

    async def fake_start(rep, actor, channel, thread_ts):
        calls.append(("start", rep, actor, channel, thread_ts))
        return 7

    async def fake_finish(run, status, cost_usd, tokens_in, tokens_out):
        calls.append(("finish", run, status, cost_usd, tokens_in, tokens_out))

    async def fake_run(prompt):
        run_usage.set({"cost_usd": 0.02, "tokens_in": 1200, "tokens_out": 300})
        return "done"

    monkeypatch.setattr(slack_events.repo, "start_run", fake_start)
    monkeypatch.setattr(slack_events.repo, "finish_run", fake_finish)
    monkeypatch.setattr(slack_events, "run_agent", fake_run)
    body = mention("<@U0BOT> repA find dentists in Denver", event_id="Ev30")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert calls == [("start", "repA", "U123", "C1", "111.222"), ("finish", 7, "succeeded", 0.02, 1200, 300)]


def test_a_failed_run_is_recorded_as_failed(client, monkeypatch):
    finished = []

    async def fake_start(*args):
        return 8

    async def fake_finish(run, status, *rest):
        finished.append((run, status))

    async def boom(prompt):
        raise RuntimeError("model down")

    monkeypatch.setattr(slack_events.repo, "start_run", fake_start)
    monkeypatch.setattr(slack_events.repo, "finish_run", fake_finish)
    monkeypatch.setattr(slack_events, "run_agent", boom)
    body = mention("<@U0BOT> hello", event_id="Ev31")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert finished == [(8, "failed")]


def test_a_tool_that_posted_the_reply_card_suppresses_the_agents_echo(client, monkeypatch):
    import request_context

    posted = []

    async def fake_post(channel, thread_ts, text, blocks=None):
        posted.append(text)

    async def agent_with_card(prompt):
        request_context.reply.get()["posted"] = True
        return "Locked: your emails will now sign off with 'Best, A'."

    monkeypatch.setattr(slack_events, "post_to_slack", fake_post)
    monkeypatch.setattr(slack_events, "run_agent", agent_with_card)
    body = mention("<@U0BOT> repA lock: sign off with 'Best, A'", event_id="Ev41")
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert posted == ["I'm on it... (as repA)"]


def test_a_reply_in_a_thread_keeps_the_threads_rep_unless_it_names_another(client, monkeypatch):
    started = []

    async def fake_start(rep, actor, channel, thread_ts):
        started.append(rep)

    async def thread_rep(channel, thread_ts):
        return "repB" if (channel, thread_ts) == ("C1", "100.0") else None

    async def no_history(prompt, *args):
        return prompt

    monkeypatch.delenv("ADMIN_SLACK_USER_IDS", raising=False)
    monkeypatch.setattr(slack_events.repo, "start_run", fake_start)
    monkeypatch.setattr(slack_events.repo, "thread_rep", thread_rep)
    monkeypatch.setattr(slack_events, "thread_prompt", no_history)
    for n, text in enumerate(["I want golf coaches in Dallas, Texas", "repA only exa"]):
        body = mention(f"<@U0BOT> {text}", event_id=f"Ev5{n}", ts=f"10{n + 1}.0", thread_ts="100.0")
        client.post("/slack/events", content=body, headers=signed_headers(body))
    body = mention("<@U0BOT> find dentists", event_id="Ev59", ts="200.0")  # a new message starts as admin
    client.post("/slack/events", content=body, headers=signed_headers(body))
    assert started == ["repB", "repA", "admin"]
    assert client.calls["posts"][0][2] == "I'm on it... (as repB)"
