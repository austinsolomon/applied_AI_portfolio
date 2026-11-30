"""The outreach flow end to end against a real Postgres (TEST_DATABASE_URL) and LangGraph's Postgres
checkpointer, with Slack and Claude replaced by fakes: leads → cards → Approve / Edit / Skip / Back
→ learning → summary."""

import asyncio
import json
import os

import psycopg
import pytest

import outreach_runner
from db import pool, repo
from db.migrate import migrate
from leadgen.deliver import format_leads
from leadgen.schema import Lead
from outreach.card import card_blocks
from outreach.draft import EmailDraft
from outreach.graph import edit_distance
from outreach.learn import Learned

URL = os.environ.get("TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


class FakeSlack:
    def __init__(self):
        self.cards: list[tuple[str, list[dict]]] = []  # every version of the card, in order
        self.posts: list[str] = []
        self.post_blocks: list[list[dict] | None] = []

    async def post_message(self, channel, thread_ts, text, blocks):
        self.cards.append((text, blocks))
        return "card.1"

    async def update_message(self, channel, ts, text, blocks):
        assert ts == "card.1"
        self.cards.append((text, blocks))

    async def post(self, channel, thread_ts, text, blocks=None):
        self.posts.append(text)
        self.post_blocks.append(blocks)


def fake_deps(slack: FakeSlack, prompts: list | None = None):
    count = {"drafts": 0}

    async def write(system, prompt, output):
        if prompts is not None:
            prompts.append(prompt)
        if output is EmailDraft:
            count["drafts"] += 1
            return EmailDraft(detail="sports massage focus", subject=f"Hello {count['drafts']}",
                              body=f"Hi there, draft {count['drafts']}.\n\nBest, A"), 0.01
        return Learned(notes="*Tone:* warm\n*Length:* under 50 words", reason="shorter", changed=True), 0.02

    async def fetch(url):
        return "We do sports massage." if url else ""

    return outreach_runner.Deps(write=write, fetch=fetch, post_message=slack.post_message,
                                update_message=slack.update_message, post=slack.post)


@pytest.fixture
def db(monkeypatch):
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade; create schema public")
    migrate(URL)
    monkeypatch.setenv("DATABASE_URL", URL)
    with psycopg.connect(URL, autocommit=True) as conn:
        yield conn


LEADS = [
    Lead("apify", "Dreamscape Massage", "https://dreamscape.example", email="hi@dreamscape.example"),
    Lead("exa", "No Email Spa", "https://noemail.example"),
    Lead("exa", "Body Works", "https://bodyworks.example", email="team@bodyworks.example"),
    Lead("apify", "Knot Out", None, email="knot@out.example"),
]


async def leadgen_run(rep="repA", leads=LEADS, notes=True) -> int:
    run = await repo.start_run(rep, "U1", "C1", "100.0")
    await repo.mark_leadgen(run, "massage therapists", "Seattle, WA", ["apify", "exa"])
    await repo.save_leadgen_result(run, leads, [], 0)
    if notes:
        await repo.add_style_version(rep, "*Tone:* warm", "- Sign off 'Best, A'", "seed", "seeded")
    return run


def scenario(flow):
    async def run():
        await pool.open_pool()
        try:
            return await flow()
        finally:
            for run_id in list(outreach_runner._prefetches):  # let background drafts finish
                await outreach_runner._finish_prefetch(run_id)
            await pool.close_pool()
    return asyncio.run(run())


async def click(run_id, action, deps, **extra):
    draft_id = await outreach_runner.waiting_on(run_id, deps)
    return await outreach_runner.resume(run_id, {"action": action, "draft_id": draft_id, **extra}, deps)


@needs_db
def test_leads_to_cards_to_summary_with_learning_from_an_edit(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        parent = await leadgen_run()
        run = await outreach_runner.start(parent, "repA", "U1", "C1", "100.0", deps=deps)
        assert slack.cards[-1][0] == "Draft 1 of 3 · repA · style v1"
        await click(run, "approve", deps)
        assert slack.cards[-1][0] == "Draft 2 of 3 · repA · style v1"
        await click(run, "edit", deps, subject="Quick idea", body="Hi, short version.\n\nBest, A")
        assert slack.cards[-1][0] == "Draft 3 of 3 · repA · style v2"  # written with the learned notes
        await click(run, "skip", deps)
        return run

    run = scenario(flow)
    assert slack.cards[-1][0] == ("Done for repA: 1 approved · 1 edited · 1 skipped of 3 drafts\n"
                                  "1 lead had no email\nStyle notes: v1 → v2 (1 learned from your edits)")
    totals = slack.cards[-1][1][1]  # one-row table of the totals on the card
    assert totals["type"] == "table" and len(totals["rows"]) == 2
    assert [c["text"] for c in totals["rows"][1]] == ["1", "1", "1", "0", "1", "v1 → v2 (1 learned)"]
    assert slack.posts[-1] == "Drafts for repA"  # one table per Slack message: drafts go right below
    table = slack.post_blocks[-1][1]
    assert table["type"] == "table" and len(table["rows"]) == 4  # header + 3 drafts
    assert [c["text"] for c in table["rows"][2]] == ["2", "Body Works", "team@bodyworks.example", "Quick idea",
                                                      "edited", "v1"]
    drafts = db.execute("""select position, decision, style_version, final_subject, edit_distance > 0, shown_at is not null
                           from drafts where run_id = %s order by position""", [run]).fetchall()
    assert drafts == [(0, "approved", 1, "Hello 1", False, True), (1, "edited", 1, "Quick idea", True, True),
                      (2, "skipped", 2, None, False, True)]
    learned = db.execute("select version, source, locked_rules, learned_from_draft_id is not null from style_notes "
                         "where rep = 'repA' order by version").fetchall()
    assert learned == [(1, "seed", "- Sign off 'Best, A'", False), (2, "learned", "- Sign off 'Best, A'", True)]
    row = db.execute("""select job, status, parent_run_id is not null, total_drafts, skipped_no_email, card_ts,
                               cost_usd, baseline_minutes, discarded_drafts from runs where id = %s""", [run]).fetchone()
    assert row[:6] == ("outreach", "succeeded", True, 3, 1, "card.1")
    # 3 drafts + 1 learning + the draft 3 prefetched with v1, discarded after the edit taught v2
    assert float(row[6]) == pytest.approx(0.06) and row[7] == 5 and row[8] == 1


@needs_db
def test_back_reopens_the_previous_card_and_undoes_its_learning(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        run = await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=deps)
        await click(run, "approve", deps)
        await click(run, "edit", deps, subject="S", body="Edited body")  # v2 learned
        await click(run, "back", deps)  # card 3 dropped, card 2 reopens, v2 undone (v3 = v1)
        reopened = slack.cards[-1]
        await click(run, "back", deps)  # one step only: nothing happens
        await click(run, "approve", deps)  # decide card 2 again
        return run, reopened

    run, reopened = scenario(flow)
    assert reopened[0] == "Draft 2 of 3 · repA · style v1 · reopened (was edited ✓)"
    assert "outreach_back" not in json.dumps(reopened[1])  # Back goes one step only
    drafts = db.execute("select position, decision, revised, style_version from drafts where run_id = %s "
                        "order by position", [run]).fetchall()
    assert drafts == [(0, "approved", False, 1), (1, "approved", True, 1), (2, None, False, 3)]
    versions = db.execute("select version, source, superseded, learned_from_draft_id from style_notes "
                          "where rep = 'repA' order by version").fetchall()
    assert [(v, s, sup) for v, s, sup, _ in versions] == [(1, "seed", False), (2, "learned", True), (3, "undo", False)]
    # draft 3 twice: the v1 prefetch after the edit, then the v2 rewrite dropped by Back
    assert db.execute("select discarded_drafts from runs where id = %s", [run]).fetchone() == (2,)


@needs_db
def test_double_clicks_and_old_cards_do_nothing(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        run = await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=deps)
        first = await outreach_runner.waiting_on(run, deps)
        assert await outreach_runner.resume(run, {"action": "approve", "draft_id": first}, deps)
        assert not await outreach_runner.resume(run, {"action": "approve", "draft_id": first}, deps)
        return run

    run = scenario(flow)
    assert db.execute("select count(*) from drafts where run_id = %s and decision is not null", [run]).fetchone() == (1,)


@needs_db
def test_no_style_notes_asks_the_rep_to_seed_first(db):
    slack = FakeSlack()

    async def flow():
        run = await outreach_runner.start(await leadgen_run(notes=False), "repA", "U1", "C1", "100.0",
                                          deps=fake_deps(slack))
        return run

    run = scenario(flow)
    assert slack.cards[0][0].startswith("⏳ Starting outreach for repA")  # acknowledged at once
    assert "has no style notes yet" in slack.cards[-1][1][0]["text"]["text"]  # …then the seed prompt
    assert db.execute("select status from runs where id = %s", [run]).fetchone() == ("succeeded",)


@needs_db
def test_drafts_follow_the_notes_and_locked_rules_and_use_the_homepage(db):
    slack, prompts = FakeSlack(), []

    async def flow():
        await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=fake_deps(slack, prompts))

    scenario(flow)
    assert "*Tone:* warm" in prompts[0] and "Sign off 'Best, A'" in prompts[0]
    assert "We do sports massage." in prompts[0] and "Dreamscape Massage" in prompts[0]


def test_card_layout_back_hidden_on_the_first_card():
    draft = {"id": 7, "style_version": 4, "subject": "Hi", "first_body": "Body", "site_detail": "sports focus"}
    lead = {"name": "Dreamscape", "website": "https://dreamscape.example", "email": "hi@d.example"}
    _, first = card_blocks(3, "repA", draft, lead, 1, 9)
    assert [b["action_id"] for b in first[-1]["elements"]] == [
        "outreach_approve", "outreach_edit", "outreach_skip", "outreach_approve_all"]
    _, third = card_blocks(3, "repA", draft, lead, 3, 9, previous={"decision": "edited"})
    assert [b["action_id"] for b in third[-1]["elements"]] == [
        "outreach_back", "outreach_approve", "outreach_edit", "outreach_skip", "outreach_approve_all"]
    assert third[-1]["elements"][1]["style"] == "primary"
    assert "Lead 2 · edited ✓" in third[0]["elements"][0]["text"]
    assert json.loads(third[-1]["elements"][0]["value"]) == {"run_id": 3, "draft_id": 7}


def test_draft_outreach_button_only_for_saved_runs_with_emails():
    _, saved = format_leads("spas", "Seattle", LEADS, [], [], run_id=12)
    assert saved[-1]["elements"][0]["action_id"] == "outreach_start"
    assert json.loads(saved[-1]["elements"][0]["value"]) == {"run_id": 12}
    assert "3 with email" in saved[-1]["elements"][0]["text"]["text"]
    _, unsaved = format_leads("spas", "Seattle", LEADS, [], [])
    assert unsaved[-1]["type"] != "actions"


def test_edit_distance():
    assert edit_distance("same", "same") == 0
    assert 0 < edit_distance("Hi there, long draft.", "Hi, short.") < 1


@needs_db
def test_a_second_click_on_draft_outreach_does_not_start_a_second_batch(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        parent = await leadgen_run()
        first = await outreach_runner.start(parent, "repA", "U1", "C1", "100.0", deps=deps)
        second = await outreach_runner.start(parent, "repA", "U1", "C1", "100.0", deps=deps)
        return first, second

    first, second = scenario(flow)
    assert first is not None and second is None
    assert "already has a draft card open" in slack.posts[-1]


@needs_db
def test_approve_all_drafts_and_approves_the_rest_without_review(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        run = await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=deps)
        await click(run, "skip", deps)
        await click(run, "approve_all", deps)  # card 2 approved, card 3 written and approved unseen
        return run

    run = scenario(flow)
    assert slack.cards[-1][0] == ("Done for repA: 2 approved · 0 edited · 1 skipped of 3 drafts\n"
                                  "1 approved with Approve all, without review\n1 lead had no email")
    drafts = db.execute("select position, decision, shown_at is not null from drafts where run_id = %s "
                        "order by position", [run]).fetchall()
    assert drafts == [(0, "skipped", True), (1, "approved", True), (2, "approved", False)]
    assert [c["text"] for c in slack.post_blocks[-1][1]["rows"][3]][4] == "approved (all)"


def test_approve_all_asks_to_confirm_and_is_hidden_on_the_last_card():
    draft = {"id": 7, "style_version": 4, "subject": "Hi", "first_body": "Body"}
    lead = {"name": "D", "website": None, "email": "d@x.example"}
    _, middle = card_blocks(3, "repA", draft, lead, 3, 9)
    rest = middle[-1]["elements"][-1]
    assert rest["action_id"] == "outreach_approve_all" and rest["text"]["text"] == "Approve all (7)"
    assert "remaining 6" in rest["confirm"]["text"]["text"]
    _, last = card_blocks(3, "repA", draft, lead, 9, 9)
    assert "outreach_approve_all" not in json.dumps(last)


@needs_db
def test_saving_the_edit_pop_up_unchanged_counts_as_an_approval(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        run = await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=deps)
        await click(run, "edit", deps, subject="Hello 1", body="Hi there, draft 1.\n\nBest, A\n")
        return run

    run = scenario(flow)
    assert db.execute("select decision from drafts where run_id = %s and position = 0", [run]).fetchone() == ("approved",)
    assert db.execute("select count(*) from style_notes where source = 'learned'").fetchone() == (0,)


@needs_db
def test_the_next_draft_is_written_while_the_card_waits(db):
    slack = FakeSlack()

    async def flow():
        deps = fake_deps(slack)
        run = await outreach_runner.start(await leadgen_run(), "repA", "U1", "C1", "100.0", deps=deps)
        await outreach_runner._finish_prefetch(run)
        ready = db.execute("select position, shown_at is null from drafts where run_id = %s order by position",
                           [run]).fetchall()
        await click(run, "approve", deps)  # card 2 uses the prefetched draft: no new Claude call for it
        return run, ready

    run, ready = scenario(flow)
    assert ready == [(0, False), (1, True)]  # card 1 shown, draft 2 waiting unseen
    rows = db.execute("select position, shown_at is not null from drafts where run_id = %s order by position",
                      [run]).fetchall()
    assert rows == [(0, True), (1, True), (2, False)]  # card 2 shown; draft 3 prefetched
    assert db.execute("select discarded_drafts from runs where id = %s", [run]).fetchone() == (0,)
