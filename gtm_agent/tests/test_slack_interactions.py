import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import slack_interactions

SECRET = "test-signing-secret"


def signed(body: bytes, secret: str = SECRET) -> dict:
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig,
            "Content-Type": "application/x-www-form-urlencoded"}


def form(payload: dict) -> bytes:
    return urlencode({"payload": json.dumps(payload)}).encode()


def click(action_id: str, user: str = "U123", **extra) -> dict:
    return {"type": "block_actions", "user": {"id": user}, "trigger_id": "TRIG",
            "channel": {"id": "C1"}, "message": {"ts": "200.0", "thread_ts": "100.0"},
            "actions": [{"action_id": action_id, "value": "v"}], **extra}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    calls = {"update": [], "modal": [], "post": []}

    async def fake_update(channel, ts, text, blocks=None):
        calls["update"].append((channel, ts, text, blocks))

    async def fake_modal(trigger_id, view):
        calls["modal"].append((trigger_id, view))

    async def fake_post(channel, thread_ts, text, blocks=None):
        calls["post"].append((channel, thread_ts, text))

    monkeypatch.setattr(slack_interactions.slack_api, "update_message", fake_update)
    monkeypatch.setattr(slack_interactions.slack_api, "open_modal", fake_modal)
    monkeypatch.setattr(slack_interactions, "post_to_slack", fake_post)
    app = FastAPI()
    app.include_router(slack_interactions.router)
    test_client = TestClient(app)
    test_client.calls = calls
    return test_client


def test_bad_signature_is_rejected(client):
    body = form(click("test_click"))
    assert client.post("/slack/interactions", content=body, headers=signed(body, "wrong")).status_code == 401


def test_click_rewrites_the_message_in_place(client):
    body = form(click("test_click"))
    assert client.post("/slack/interactions", content=body, headers=signed(body)).status_code == 200
    assert client.calls["update"] == [("C1", "200.0", "✓ Button click received from <@U123>.", [])]


def test_modal_button_opens_a_pop_up_with_the_trigger_id(client):
    body = form(click("test_modal"))
    client.post("/slack/interactions", content=body, headers=signed(body))
    [(trigger, view)] = client.calls["modal"]
    assert trigger == "TRIG" and view["callback_id"] == "test_modal_submit"
    assert json.loads(view["private_metadata"]) == {"channel": "C1", "thread_ts": "100.0"}


def test_pop_up_submission_answers_in_the_thread_and_closes(client):
    submission = {"type": "view_submission", "user": {"id": "U123"},
                  "view": {"callback_id": "test_modal_submit",
                           "private_metadata": json.dumps({"channel": "C1", "thread_ts": "100.0"}),
                           "state": {"values": {"note": {"text": {"value": "hello"}}}}}}
    body = form(submission)
    response = client.post("/slack/interactions", content=body, headers=signed(body))
    assert response.status_code == 200 and response.content == b""  # empty 200 closes the pop-up
    assert client.calls["post"] == [("C1", "100.0", "✓ Pop-up received: hello")]


def test_unknown_or_stale_buttons_do_nothing(client):
    body = form(click("no_such_button"))
    assert client.post("/slack/interactions", content=body, headers=signed(body)).status_code == 200
    assert client.calls == {"update": [], "modal": [], "post": []}


def test_users_off_the_allow_list_are_ignored(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "UADMIN")
    body = form(click("test_click", user="U999"))
    client.post("/slack/interactions", content=body, headers=signed(body))
    assert client.calls["update"] == []


def test_handlers_register_by_id():
    assert {"test_click", "test_modal"} <= set(slack_interactions.ACTION_HANDLERS)
    assert "test_modal_submit" in slack_interactions.SUBMIT_HANDLERS
