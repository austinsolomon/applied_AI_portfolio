"""Runs the outreach graph from Slack: start a batch, and resume it on every card click.

    leads table [Draft outreach]  or  "@gtm-agent repA draft outreach"
         │
         ▼
    start()  → outreach run row → graph runs to the first card, then pauses (interrupt)
         │
    [← Back] [Approve] [Edit] [Skip]   → /slack/interactions → handlers below
         │  check: the clicker may act for the batch's rep, the click is for the card on screen
         │  the card loses its buttons at once ("Approved ✓ · writing the next draft…")
         ▼
    resume() → Command(resume={action, draft_id, subject?, body?}) → next card, or the summary

One lock per batch makes clicks run one at a time, and a click whose draft isn't the one the
graph is waiting on (a double click, an old card) is dropped. After each card is shown, the next
lead's draft is written in the background (prefetch), and a click waits for it to finish first. The graph's state is in LangGraph's
Postgres checkpointer (db/pool.py), so a batch resumes after a restart.
"""

import asyncio
import json

from fastapi import BackgroundTasks
from langgraph.types import Command

import graphs_path  # noqa: F401  puts gtm_agent_graphs/ on the import path
import llm
import slack_api
import style
from db import pool, repo
from outreach.card import working_blocks  # noqa: E402
from outreach.graph import build_graph, write_draft_at  # noqa: E402
from outreach.site import fetch_homepage  # noqa: E402
from slack_events import post_to_slack
from slack_interactions import on_action, on_submit

_graphs: dict[int, object] = {}
_locks: dict[int, asyncio.Lock] = {}
# The next card's draft being written in the background, per batch (see prefetch()).
_prefetches: dict[int, asyncio.Task] = {}
# Running batches. asyncio keeps only weak references to tasks, so they're held here until done.
_running: set[asyncio.Task] = set()


class Deps:
    """Everything the graph touches outside itself. Tests swap the Slack and Claude parts."""

    def __init__(self, write=llm.structured, fetch=fetch_homepage, post_message=None, update_message=None,
                 post=None):
        self.write = write
        self.fetch_homepage = fetch
        self._post_message = post_message or slack_api.post_message
        self._update_message = update_message or slack_api.update_message
        self.post = post or post_to_slack

    current_style = staticmethod(style.current)
    leads = staticmethod(repo.run_leads)
    set_counts = staticmethod(repo.set_outreach_counts)
    set_card_ts = staticmethod(repo.set_card_ts)
    save_draft = staticmethod(repo.save_draft)
    get_draft = staticmethod(repo.get_draft)
    mark_shown = staticmethod(repo.mark_shown)
    record_decision = staticmethod(repo.record_decision)
    discard_draft = staticmethod(repo.discard_draft)
    decision_counts = staticmethod(repo.decision_counts)
    learned_count = staticmethod(repo.learned_count)
    unreviewed = staticmethod(repo.unreviewed_count)
    batch_drafts = staticmethod(repo.batch_drafts)
    add_run_cost = staticmethod(repo.add_run_cost)
    finish = staticmethod(repo.finish_outreach)

    async def post_card(self, channel: str, thread_ts: str, text: str, blocks: list[dict]) -> str | None:
        return await self._post_message(channel, thread_ts, text, blocks)

    async def update_card(self, channel: str, ts: str, text: str, blocks: list[dict]) -> None:
        await self._update_message(channel, ts, text, blocks)

    async def say(self, channel: str, thread_ts: str, card_ts: str | None, text: str,
                  blocks: list[dict] | None = None) -> None:
        """Replace the placeholder card with a message (or post it, if there's no card)."""
        blocks = blocks or [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
        if card_ts:
            await self.update_card(channel, card_ts, text, blocks)
        else:
            await self.post(channel, thread_ts, text, blocks)

    async def ask_to_seed(self, channel: str, thread_ts: str, rep: str, card_ts: str | None = None) -> None:
        text, blocks = style.card(rep, None)
        blocks[0]["text"]["text"] = (f"*{rep} has no style notes yet,* so there's nothing to write the drafts from. "
                                     "Start them here, then click *Draft outreach* on the leads table again:")
        await self.say(channel, thread_ts, card_ts, text, blocks)

    async def save_learned(self, rep: str, notes: str, locked: str, reason: str, draft_id: int, cost: float) -> None:
        await repo.add_learned_version(rep, notes, locked, reason, draft_id, cost)

    async def undo_learning(self, rep: str, draft: dict) -> None:
        """Back reopened an edited draft: restore the notes it was written with, drop what it taught."""
        if await repo.learned_version(draft["id"]) is None:
            return
        before = next((v for v in await repo.style_versions(rep) if v["version"] == draft["style_version"]), None)
        await repo.supersede_learning(draft["id"])
        if before is not None:
            await repo.add_style_version(rep, before["notes"], before["locked_rules"], "undo",
                                         f"Back: undid learning, back to v{before['version']}")


def graph():
    """The compiled graph on the current checkpointer (rebuilt if the pool was reopened)."""
    saver = pool.checkpointer()
    key = id(saver)
    if key not in _graphs:
        _graphs.clear()
        _graphs[key] = build_graph(checkpointer=saver)
    return _graphs[key]


def _config(run_id: int, deps: Deps) -> dict:
    return {"configurable": {"thread_id": f"outreach-{run_id}", "deps": deps}}


async def _run(run_id: int, value, channel: str, thread_ts: str, deps: Deps) -> None:
    """Run the graph until its next pause or the end, then prefetch; a crash is reported in the thread."""
    try:
        await graph().ainvoke(value, _config(run_id, deps))
    except Exception as error:  # say so in the thread instead of going quiet
        print("Outreach error:", repr(error), flush=True)
        await deps.post(channel, thread_ts, f"Sorry, outreach stopped: {error}")
        await repo.finish_outreach(run_id, "failed")
        return
    _prefetches[run_id] = asyncio.create_task(prefetch(run_id, deps))


async def prefetch(run_id: int, deps: Deps) -> None:
    """While a card waits, write the next lead's draft with the current notes.

    Approve or Skip then shows it at once. If an edit changes the notes first, the graph's
    draft_next sees the older style version, discards this draft and writes a new one. A failure
    only costs the speed-up: draft_next writes the draft itself.
    """
    try:
        snapshot = await graph().aget_state(_config(run_id, deps))
        state = snapshot.values
        if not snapshot.next or "leads" not in state:
            return  # the batch ended
        position = state["position"] + 1
        if position < len(state["leads"]):
            style_now = await deps.current_style(state["rep"])
            await write_draft_at(state, deps, position, style_now)
    except Exception as error:  # the prefetch is only a speed-up
        print("Prefetch failed:", repr(error), flush=True)


async def _finish_prefetch(run_id: int) -> None:
    """Wait for a running prefetch, so it and the click never write the same draft at once."""
    task = _prefetches.pop(run_id, None)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


async def start(parent_run_id: int, rep: str, actor: str | None, channel: str, thread_ts: str,
                request_run_id: int | None = None, deps: Deps | None = None) -> int | None:
    """Start a batch for a leadgen run's leads. Returns the outreach run id (None without a database)."""
    deps = deps or Deps()
    if not pool.ready() or pool.checkpointer() is None:
        await deps.post(channel, thread_ts, "Outreach needs the database, and it isn't connected right now.")
        return None
    if await repo.open_outreach(parent_run_id, rep):
        await deps.post(channel, thread_ts, f"{rep} already has a draft card open for these leads in this "
                                            "thread; carry on there.")
        return None
    run_id = await repo.start_outreach(request_run_id, parent_run_id, rep, actor, channel, thread_ts)
    if run_id is None:
        return None
    # Acknowledge at once: this message becomes the card (or the "seed your notes" prompt).
    working = f"⏳ Starting outreach for {rep}: reading the first lead's website and writing a draft…"
    card_ts = await deps.post_card(channel, thread_ts, working,
                                   [{"type": "context", "elements": [{"type": "mrkdwn", "text": working}]}])
    if card_ts:
        await repo.set_card_ts(run_id, card_ts)
    async with _locks.setdefault(run_id, asyncio.Lock()):
        await _run(run_id, {"run_id": run_id, "parent_run_id": parent_run_id, "rep": rep, "channel": channel,
                            "thread_ts": thread_ts, "card_ts": card_ts}, channel, thread_ts, deps)
    return run_id


def start_in_background(*args, **kwargs) -> None:
    task = asyncio.create_task(start(*args, **kwargs))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def waiting_on(run_id: int, deps: Deps | None = None) -> int | None:
    """The draft id the paused batch is waiting on, or None if it isn't waiting."""
    state = await graph().aget_state(_config(run_id, deps or Deps()))
    for task in state.tasks:
        for pending in task.interrupts:
            return pending.value.get("draft_id")
    return None


async def resume(run_id: int, decision: dict, deps: Deps | None = None) -> bool:
    """Apply one click. False (and nothing happens) if the batch isn't waiting on that draft."""
    deps = deps or Deps()
    run = await repo.run_info(run_id)
    if run is None:
        return False
    async with _locks.setdefault(run_id, asyncio.Lock()):
        if await waiting_on(run_id, deps) != decision.get("draft_id"):
            return False  # double click or an old card
        await _finish_prefetch(run_id)
        await _run(run_id, Command(resume=decision), run["channel"], run["thread_ts"], deps)
    return True


# ---------- Slack: the [Draft outreach] button and the card's buttons ----------

def _value(payload: dict) -> dict:
    return json.loads(payload["actions"][0].get("value") or "{}")


@on_action("outreach_start")
async def handle_start(payload: dict, background: BackgroundTasks) -> None:
    """[Draft outreach] under a leads table: one batch for that table's rep."""
    parent = await repo.leadgen_run(_value(payload).get("run_id", 0))
    user = payload["user"]["id"]
    if parent is None or not style.may_act_as(user, parent["rep"]):
        return
    # The button stays on the table (e.g. to try again after seeding style notes); start() refuses
    # a second batch while one for these leads is still open.
    background.add_task(start, parent["id"], parent["rep"], user, parent["channel"], parent["thread_ts"])


NOTES = {"approve": "Approved ✓ · writing the next draft…", "skip": "Skipped · writing the next draft…",
         "back": "← Going back to the previous draft…",
         "approve_all": "Approving all · writing and approving the remaining drafts (about a minute)…"}


async def _click(payload: dict) -> tuple[int, dict, dict] | None:
    """(run id, button value, run) for a card click this user may make, else None."""
    value = _value(payload)
    run = await repo.run_info(value.get("run_id", 0))
    if run is None or run["job"] != "outreach" or not style.may_act_as(payload["user"]["id"], run["rep"]):
        return None
    return run["id"], value, run


async def _decide(payload: dict, action: str) -> tuple | None:
    click = await _click(payload)
    if click is None:
        return None
    run_id, value, run = click
    blocks = working_blocks(payload["message"].get("blocks", []), NOTES[action])
    return run_id, value, run, blocks


async def _apply(run_id: int, channel: str, card_ts: str, note_blocks: list[dict] | None, decision: dict) -> None:
    if note_blocks is not None:
        await slack_api.update_message(channel, card_ts, "Working…", note_blocks)
    await resume(run_id, decision)


for _action in ("approve", "skip", "back", "approve_all"):
    def _make(action: str):
        async def handler(payload: dict, background: BackgroundTasks) -> None:
            decided = await _decide(payload, action)
            if decided is None:
                return
            run_id, value, run, blocks = decided
            background.add_task(_apply, run_id, payload["channel"]["id"], payload["message"]["ts"], blocks,
                                {"action": action, "draft_id": value.get("draft_id"), "actor": payload["user"]["id"]})
        return handler
    on_action(f"outreach_{_action}")(_make(_action))


@on_action("outreach_edit")
async def handle_edit(payload: dict, background: BackgroundTasks) -> None:
    """Open the edit pop-up now (3-second window) with the draft filled in."""
    click = await _click(payload)
    if click is None:
        return
    run_id, value, run = click
    draft = await repo.draft_by_id(value.get("draft_id", 0))
    if draft is None:
        return
    where = {"run_id": run_id, "draft_id": draft["id"], "channel": payload["channel"]["id"],
             "card_ts": payload["message"]["ts"]}

    def field(block_id: str, label: str, initial: str, multiline: bool) -> dict:
        return {"type": "input", "block_id": block_id, "label": {"type": "plain_text", "text": label},
                "element": {"type": "plain_text_input", "action_id": "text", "multiline": multiline,
                            "initial_value": initial, "max_length": 3_000}}

    await slack_api.open_modal(payload["trigger_id"], {
        "type": "modal", "callback_id": "outreach_edit", "private_metadata": json.dumps(where),
        "title": {"type": "plain_text", "text": "Edit draft"}, "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [field("subject", "Subject", draft["subject"], False), field("body", "Email", draft["first_body"], True),
                   {"type": "context", "elements": [{"type": "mrkdwn", "text":
                    "Your version is final for this lead, and your style notes learn from the changes."}]}],
    })


@on_submit("outreach_edit")
async def handle_edit_submit(payload: dict, background: BackgroundTasks) -> None:
    where = json.loads(payload["view"]["private_metadata"])
    run = await repo.run_info(where["run_id"])
    if run is None or not style.may_act_as(payload["user"]["id"], run["rep"]):
        return
    values = payload["view"]["state"]["values"]
    note = [{"type": "context", "elements": [{"type": "mrkdwn",
             "text": "Edited ✓ · learning from your edit, then writing the next draft…"}]}]
    background.add_task(_apply, run["id"], where["channel"], where["card_ts"], note,
                        {"action": "edit", "draft_id": where["draft_id"], "actor": payload["user"]["id"],
                         "subject": values["subject"]["text"]["value"] or "",
                         "body": values["body"]["text"]["value"] or ""})
