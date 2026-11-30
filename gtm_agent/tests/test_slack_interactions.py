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
    seen = []

    async def handler(payload, background):
        seen.append(payload)

    monkeypatch.setitem(slack_interactions.ACTION_HANDLERS, "probe", handler)
    monkeypatch.setitem(slack_interactions.SUBMIT_HANDLERS, "probe_view", handler)
    app = FastAPI()
    app.include_router(slack_interactions.router)
    test_client = TestClient(app)
    test_client.seen = seen
    return test_client


def post(client, payload, secret=SECRET):
    body = form(payload)
    return client.post("/slack/interactions", content=body, headers=signed(body, secret))


def test_bad_signature_is_rejected(client):
    assert post(client, click("probe"), "wrong").status_code == 401
    assert client.seen == []


def test_clicks_reach_their_handler_by_action_id(client):
    assert post(client, click("probe")).status_code == 200
    assert [p["actions"][0]["action_id"] for p in client.seen] == ["probe"]


def test_pop_up_submissions_reach_their_handler_and_close(client):
    response = post(client, {"type": "view_submission", "user": {"id": "U123"}, "view": {"callback_id": "probe_view"}})
    assert response.status_code == 200 and response.content == b""  # empty 200 closes the pop-up
    assert len(client.seen) == 1


def test_unknown_or_stale_buttons_do_nothing(client):
    assert post(client, click("no_such_button")).status_code == 200
    assert client.seen == []


def test_users_off_the_allow_list_are_ignored(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "UADMIN")
    post(client, click("probe", user="U999"))
    assert client.seen == []
