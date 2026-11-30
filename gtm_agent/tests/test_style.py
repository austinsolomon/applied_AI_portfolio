"""Style notes (style.py): versions, locked rules, undo, the card, its buttons, and the agent's tool.

Database tests run against a real Postgres (TEST_DATABASE_URL); Claude is replaced by a fake writer.
"""

import asyncio
import json
import os

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import style
from db import pool
from db.migrate import migrate
from gtm_tools import create_style_tool
from request_context import persona, run_id, slack_thread
from test_slack_interactions import SECRET, click, form, signed

URL = os.environ.get("TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


def fake_writer(notes: str, reason: str = "fake", cost: float = 0.01, prompts: list | None = None):
    async def write(prompt):
        if prompts is not None:
            prompts.append(prompt)
        return style.Draft(notes=notes, reason=reason), cost
    return write


def with_pool(coro_fn):
    async def scenario():
        await pool.open_pool()
        try:
            return await coro_fn()
        finally:
            await pool.close_pool()
    return asyncio.run(scenario())


@pytest.fixture
def db(monkeypatch):
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade; create schema public")
    migrate(URL)
    monkeypatch.setenv("DATABASE_URL", URL)
    with psycopg.connect(URL, autocommit=True) as conn:
        yield conn


@needs_db
def test_every_change_is_a_new_version_and_locked_rules_survive(db):
    prompts = []

    async def flow():
        v1 = await style.seed("repA", "describe", "short and warm", fake_writer("*Tone:* warm", "seeded"))
        v2 = await style.lock("repA", "Sign off with 'Best, A'")
        v3 = await style.change("repA", "make it shorter", fake_writer("*Tone:* warm\n*Length:* 50 words",
                                                                        prompts=prompts))
        return v1, v2, v3

    v1, v2, v3 = with_pool(flow)
    assert [v["version"] for v in (v1, v2, v3)] == [1, 2, 3]
    assert [v["source"] for v in (v1, v2, v3)] == ["seed", "manual", "manual"]
    assert v3["locked_rules"] == "- Sign off with 'Best, A'"  # the change didn't touch it
    assert "Sign off with 'Best, A'" in prompts[0]  # Claude was told not to contradict it
    assert float(db.execute("select cost_usd from style_notes where version = 3").fetchone()[0]) == pytest.approx(0.01)


@needs_db
def test_undo_copies_the_previous_version_and_twice_goes_back_twice(db):
    async def flow():
        await style.seed("repA", "describe", "x", fake_writer("A"))
        await style.change("repA", "y", fake_writer("B"))
        await style.change("repA", "z", fake_writer("C"))
        first = await style.undo("repA")
        second = await style.undo("repA")
        with pytest.raises(style.StyleError):
            await style.undo("repA")
        return first, second

    first, second = with_pool(flow)
    assert (first["version"], first["notes"], first["source"]) == (4, "B", "undo")
    assert (second["version"], second["notes"]) == (5, "A")


@needs_db
def test_another_reps_notes_are_never_touched(db):
    async def flow():
        await style.seed("repB", "template")
        await style.seed("repA", "describe", "x", fake_writer("A"))
        await style.change("repA", "y", fake_writer("B"))
        return await style.current("repB")

    repb = with_pool(flow)
    assert repb["version"] == 1 and "*Tone:*" in repb["notes"] and repb["reason"] == "starter template"


@needs_db
def test_change_and_lock_need_notes_first(db):
    async def flow():
        for op in (style.change("repA", "shorter", fake_writer("x")), style.lock("repA", "rule"), style.undo("repA")):
            with pytest.raises(style.StyleError):
                await op
        return await style.current("repA")

    assert with_pool(flow) is None


def test_without_a_database_style_notes_say_so():
    with pytest.raises(style.StyleError, match="database"):
        asyncio.run(style.current("repA"))


def test_card_without_notes_offers_three_ways_to_start():
    text, blocks = style.card("repA", None)
    assert text == "repA has no style notes yet."
    assert [b["action_id"] for b in blocks[-1]["elements"]] == [
        "style_seed_emails", "style_seed_describe", "style_seed_template"]


def test_card_with_notes_shows_version_locked_rules_and_buttons():
    version = {"version": 4, "source": "manual", "reason": "shorter closings", "notes": "*Tone:* warm",
               "locked_rules": "- Best, A"}
    text, blocks = style.card("repA", version)
    assert text == "repA's style notes · v4 · manual · shorter closings"
    assert "🔒" in blocks[2]["text"]["text"]
    assert [b["action_id"] for b in blocks[-1]["elements"]] == ["style_edit", "style_undo"]
    assert json.loads(blocks[-1]["elements"][0]["value"]) == {"rep": "repA"}
    _, first = style.card("repA", {**version, "version": 1, "locked_rules": ""})
    assert [b["action_id"] for b in first[-1]["elements"]] == ["style_edit"]  # nothing to undo yet


@needs_db
def test_the_tool_posts_the_card_for_the_acting_rep(db):
    posted = []

    async def post(channel, thread_ts, text, blocks=None):
        posted.append((channel, thread_ts, text))

    async def flow():
        slack_thread.set(("C1", "100.0"))
        persona.set("repA")
        run_id.set(None)
        handler = create_style_tool(post=post).handler
        await handler({"action": "show"})
        await handler({"action": "seed", "source": "template"})
        return await handler({"action": "change"})  # no text: Claude isn't called, the error is returned

    with_pool(flow)
    assert posted == [("C1", "100.0", "repA has no style notes yet."),
                      ("C1", "100.0", "repA's style notes · v1 · seed · starter template")]


@pytest.fixture
def slack(monkeypatch):
    """The interactions route with style's handlers, and every Slack call recorded."""
    import slack_interactions

    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    monkeypatch.delenv("ADMIN_SLACK_USER_IDS", raising=False)
    calls = {"update": [], "modal": [], "post": []}

    async def update(channel, ts, text, blocks=None):
        calls["update"].append((ts, [b["type"] for b in blocks or []], text))

    async def modal(trigger_id, view):
        calls["modal"].append(view)

    async def post(channel, thread_ts, text, blocks=None):
        calls["post"].append(text)

    async def post_message(channel, thread_ts, text, blocks):
        calls["post"].append(text)
        return "status.1"

    monkeypatch.setattr(style.slack_api, "update_message", update)
    monkeypatch.setattr(style.slack_api, "post_message", post_message)
    monkeypatch.setattr(style.slack_api, "open_modal", modal)
    monkeypatch.setattr(style, "post_to_slack", post)
    app = FastAPI()
    app.include_router(slack_interactions.router)
    client = TestClient(app)
    client.calls = calls
    return client


def send(client, payload):
    body = form(payload)
    return client.post("/slack/interactions", content=body, headers=signed(body))


def style_click(action_id, rep="repA", user="U123"):
    payload = click(action_id, user=user)
    payload["actions"][0]["value"] = json.dumps({"rep": rep})
    payload["message"]["blocks"] = [{"type": "section", "text": {"type": "mrkdwn", "text": "old"}},
                                    {"type": "actions", "elements": []}]
    return payload


def test_paste_emails_opens_a_pop_up_that_remembers_where_to_answer(slack):
    send(slack, style_click("style_seed_emails"))
    [view] = slack.calls["modal"]
    assert view["callback_id"] == "style_seed"
    assert json.loads(view["private_metadata"]) == {"channel": "C1", "thread_ts": "100.0", "message_ts": "200.0",
                                                     "rep": "repA", "source": "emails"}


def test_only_admins_or_the_rep_can_click(slack, monkeypatch):
    monkeypatch.setenv("ADMIN_SLACK_USER_IDS", "UADMIN")
    send(slack, style_click("style_seed_emails", user="U999"))
    send(slack, style_click("style_seed_emails", rep="nobody", user="UADMIN"))
    assert slack.calls["modal"] == []


@needs_db
def test_template_and_undo_buttons_change_the_notes_and_record_a_style_run(slack, db, monkeypatch):
    # The test client runs background tasks in its own event loop, so open the pool inside a handler call.
    original = style.run_from_slack

    async def with_open_pool(*args, **kwargs):
        await pool.open_pool()
        try:
            await original(*args, **kwargs)
        finally:
            await pool.close_pool()

    monkeypatch.setattr(style, "run_from_slack", with_open_pool)
    send(slack, style_click("style_seed_template"))
    used, done = slack.calls["update"]
    assert used[:2] == ("200.0", ["section"])  # the used card loses its buttons
    assert slack.calls["post"] == ["⏳ Starting repA's style notes from the template…"]  # acknowledged at once
    assert done == ("status.1", ["context", "section", "actions"],
                    "repA's style notes · v1 · seed · starter template")  # …then replaced by the card
    send(slack, style_click("style_undo"))
    assert slack.calls["update"][-1][2] == "There's no earlier version of repA's style notes to go back to."
    runs = db.execute("select job, rep, actor_slack_user_id, status from runs order by id").fetchall()
    assert runs == [("style", "repA", "U123", "succeeded"), ("style", "repA", "U123", "failed")]


@needs_db
def test_compare_shows_only_the_sections_that_changed(db):
    async def flow():
        await style.seed("repA", "describe", "x", fake_writer("*Tone:* warm\n*Length:* 60-90 words\n*Ask:* 14-minute call"))
        await style.change("repA", "y", fake_writer("*Tone:* warm\n*Length:* 50 words, short paragraphs\n"
                                                    "*Ask:* 30-minute call", reason="shorter, 30-minute ask"))
        await style.lock("repA", "Best, AS")
        default = await style.compare("repA")
        asked = await style.compare("repA", "compare v1 and v2")
        return default, asked

    (title, blocks), (asked_title, asked_blocks) = with_pool(flow)
    assert title == "repA's style notes · v1 → v3" and asked_title == "repA's style notes · v1 → v2"
    text = json.dumps(blocks, ensure_ascii=False)
    assert "v2 · manual · shorter, 30-minute ask" in text and "*Length*" in text and "*Ask*" in text
    assert "*Tone*" not in text and "Unchanged: Tone" in text and "Locked rules" in text
    assert "Locked rules" not in json.dumps(asked_blocks)


def test_sections_reads_the_notes_format():
    assert style.sections("*Tone:* warm\n*Length:* short\ncontinued") == {"Tone": "warm", "Length": "short continued"}
