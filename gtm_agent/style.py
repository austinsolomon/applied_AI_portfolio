"""Style notes: one living, versioned document per rep that outreach drafts are written from.

    @gtm-agent repA show my style notes
      no notes yet → "repA has no style notes yet."  [Paste emails] [Describe] [Use template]
      has notes    → "repA's style notes · v4 · manual · shorter emails"
                     notes … 🔒 locked rules …       [Edit] [Undo last change]

    seed     emails or a description → Claude writes v1 (the template is saved as is)
    change   "make my emails shorter" → Claude rewrites the notes; locked rules untouched
    lock     "always sign off with 'Best, A'" → added to the locked rules
    undo     a new version copying the one before the last change
    edit     the Edit pop-up saves the rep's own text

Every change is a new row in style_notes (db/repo.py); nothing is overwritten. Reached two ways:
the agent's `style` tool (gtm_tools.py) for typed requests, and the card's buttons and pop-ups
(handlers below, registered with slack_interactions). Both record a runs row with job "style".
"""

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import BackgroundTasks
from pydantic import BaseModel, Field

import llm
import slack_api
from db import pool, repo
from settings import REPS
from slack_events import is_admin, post_to_slack
from slack_interactions import on_action, on_submit

SECTIONS = ("Tone", "Length", "Opening", "Body", "Ask", "Sign-off")
MAX_NOTES_CHARS = 2_500  # fits a Slack pop-up field (3,000) with room to edit

HERE = Path(__file__).resolve().parent
TEMPLATE_PATHS = [d / "gtm_agent_graphs" / "outreach" / "style_template.md" for d in (HERE, HERE.parent)]

class Draft(BaseModel):
    notes: str = Field(description="The style notes: one line per section, each starting with *Section:*")
    reason: str = Field(description="What changed and why, in under 10 words")


SYSTEM = f"""You maintain a sales rep's email style notes: short instructions an assistant follows to write
cold outreach emails the way this rep would.

Format: exactly these sections, in order, one or two lines each, each line starting with the
section name in asterisks: {", ".join(f"*{s}:*" for s in SECTIONS)}. Under {MAX_NOTES_CHARS} characters
in total. Concrete and checkable ("60-90 words"), not vague ("be concise").

Describe style only: tone, length, structure, openings, asks, sign-offs. Never copy facts about a
particular lead or company (names, cities, prices) into the notes.

Locked rules are the rep's fixed requirements. They are kept separately and are not yours to
change: don't repeat them in the notes and never contradict them.

reason: what changed and why, in under 10 words."""

Writer = Callable[[str], Awaitable[tuple[Draft, float]]]


async def write_with_claude(prompt: str) -> tuple[Draft, float]:
    """One Claude call returning notes + reason (structured output), and what it cost."""
    return await llm.structured(SYSTEM, prompt, Draft)


class StyleError(Exception):
    """A request that can't be done (no database, nothing to undo, …); its text goes to Slack."""


async def _versions(rep: str) -> list[dict]:
    if not pool.ready():
        raise StyleError("Style notes need the database, and it isn't connected right now.")
    return await repo.style_versions(rep)


async def current(rep: str) -> dict | None:
    """The rep's latest version, or None if they have no notes yet."""
    versions = await _versions(rep)
    return versions[-1] if versions else None


async def _save(rep: str, notes: str, locked: str, source: str, reason: str, cost: float = 0) -> dict:
    row = await repo.add_style_version(rep, notes.strip()[:MAX_NOTES_CHARS], locked.strip(), source, reason, cost)
    if row is None:
        raise StyleError("Couldn't save the style notes (database error). Try again in a minute.")
    row["cost_usd"] = cost
    return row


def _template() -> str:
    for path in TEMPLATE_PATHS:
        if path.is_file():
            return path.read_text()
    raise StyleError("The starter template is missing from this deploy.")


async def seed(rep: str, source: str, text: str = "", write: Writer = write_with_claude) -> dict:
    """First notes (or a fresh start) from pasted emails, a description, or the starter template."""
    locked = (await current(rep) or {}).get("locked_rules", "")
    if source == "template":
        return await _save(rep, _template(), locked, "seed", "starter template")
    if not text.strip():
        raise StyleError("Paste a few emails or describe the style, and I'll write the notes from that.")
    what = "These are emails the rep wrote. Infer their style" if source == "emails" else \
        "The rep describes their style like this. Turn it into notes"
    draft, cost = await write(f"{what}:\n\n{text.strip()}\n\nLocked rules (don't repeat):\n{locked or '(none)'}")
    return await _save(rep, draft.notes, locked, "seed", draft.reason, cost)


async def change(rep: str, request: str, write: Writer = write_with_claude) -> dict:
    """Rewrite the notes as asked ("make my emails shorter"); locked rules pass through untouched."""
    now = await current(rep)
    if now is None:
        raise StyleError(f"{rep} has no style notes yet, so there's nothing to change. Seed them first.")
    if not request.strip():
        raise StyleError("Say what to change, e.g. \"make my emails shorter\".")
    draft, cost = await write(
        f"Current notes:\n{now['notes']}\n\nLocked rules (don't repeat or contradict):\n"
        f"{now['locked_rules'] or '(none)'}\n\nThe rep asks: {request.strip()}\n\n"
        "Return the full updated notes, changing only what the request needs.")
    return await _save(rep, draft.notes, now["locked_rules"], "manual", draft.reason, cost)


async def lock(rep: str, rule: str) -> dict:
    """Add a fixed rule that later changes and learning never touch."""
    now = await current(rep)
    if now is None:
        raise StyleError(f"{rep} has no style notes yet. Seed them first, then lock rules.")
    if not rule.strip():
        raise StyleError("Say which rule to lock, e.g. \"lock: sign off with 'Best, A'\".")
    rule = rule.strip().removeprefix("-").strip()
    locked = "\n".join(line for line in [now["locked_rules"], f"- {rule}"] if line)
    return await _save(rep, now["notes"], locked, "manual", f"locked: {rule}"[:80])


async def undo(rep: str) -> dict:
    """Undo the last change: a new version copying the one before it. Undo twice goes back twice."""
    stack: list[dict] = []
    for version in await _versions(rep):
        if version["source"] == "undo":
            stack.pop()  # an undo cancels the change on top
        else:
            stack.append(version)
    if len(stack) < 2:
        raise StyleError(f"There's no earlier version of {rep}'s style notes to go back to.")
    target = stack[-2]
    return await _save(rep, target["notes"], target["locked_rules"], "undo", f"back to v{target['version']}")


async def save_manual(rep: str, notes: str, locked: str) -> dict:
    """The rep's own text from the Edit pop-up."""
    if not notes.strip():
        raise StyleError("The notes can't be empty.")
    return await _save(rep, notes, locked, "manual", "edited by hand")


# ---------- comparing two versions ----------

SECTION_LINE = re.compile(r"^\*?([A-Za-z-]+):\*?\s*(.*)$")


def sections(notes: str) -> dict[str, str]:
    """{"Tone": "…", "Length": "…", …} from the notes' "*Section:* text" lines."""
    found: dict[str, str] = {}
    current = None
    for line in notes.splitlines():
        match = SECTION_LINE.match(line.strip())
        if match and match.group(1) in SECTIONS:
            current = match.group(1)
            found[current] = match.group(2).strip()
        elif current and line.strip():
            found[current] += " " + line.strip()
    return found


async def compare(rep: str, text: str = "") -> tuple[str, list[dict]]:
    """Two versions side by side, section by section (default: the first and the latest)."""
    versions = await _versions(rep)
    if len(versions) < 2:
        raise StyleError(f"{rep} has only {len(versions)} version of style notes, so there's nothing to compare.")
    by_number = {v["version"]: v for v in versions}
    asked = [int(n) for n in re.findall(r"\d+", text)][:2]
    old_n, new_n = (sorted(asked) if len(asked) == 2 else (versions[0]["version"], versions[-1]["version"]))
    if old_n not in by_number or new_n not in by_number:
        raise StyleError(f"{rep}'s style notes go from v1 to v{versions[-1]['version']}.")
    old, new = by_number[old_n], by_number[new_n]
    between = [v for v in versions if old_n < v["version"] <= new_n]
    title = f"{rep}'s style notes · v{old_n} → v{new_n}"
    history = "\n".join(f"v{v['version']} · {v['source']}" + (f" · {v['reason']}" if v.get("reason") else "")
                        for v in between)
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": history[:2_900]}]}]
    a, b = sections(old["notes"]), sections(new["notes"])
    same = [name for name in SECTIONS if a.get(name) == b.get(name)]
    for name in SECTIONS:
        if a.get(name) != b.get(name):
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": (
                f"*{name}*\nv{old_n}: {a.get(name) or '—'}\nv{new_n}: {b.get(name) or '—'}")[:2_900]}})
    if old["locked_rules"] != new["locked_rules"]:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": (
            f"*🔒 Locked rules*\nv{old_n}: {old['locked_rules'] or '—'}\nv{new_n}: {new['locked_rules'] or '—'}")[:2_900]}})
    if same:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "Unchanged: " + ", ".join(same)}]})
    return title, blocks


# ---------- the Slack card ----------

def _button(action_id: str, text: str, rep: str, primary: bool = False) -> dict:
    button = {"type": "button", "action_id": action_id, "text": {"type": "plain_text", "text": text},
              "value": json.dumps({"rep": rep})}
    return {**button, "style": "primary"} if primary else button


def card(rep: str, version: dict | None) -> tuple[str, list[dict]]:
    """The style notes message: (notification text, blocks)."""
    if version is None:
        text = f"{rep} has no style notes yet."
        return text, [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{text}* Start from one of these:"}},
            {"type": "actions", "elements": [_button("style_seed_emails", "Paste emails", rep, primary=True),
                                             _button("style_seed_describe", "Describe", rep),
                                             _button("style_seed_template", "Use template", rep)]},
        ]
    text = f"{rep}'s style notes · v{version['version']} · {version['source']}"
    if version.get("reason"):
        text += f" · {version['reason']}"
    blocks = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": version["notes"][:2_900]}},
    ]
    if version["locked_rules"]:
        blocks.append({"type": "section", "text": {"type": "mrkdwn",
                                                   "text": f"🔒 *Locked rules*\n{version['locked_rules'][:2_800]}"}})
    buttons = [_button("style_edit", "Edit", rep, primary=True)]
    if version["version"] > 1:
        buttons.append(_button("style_undo", "Undo last change", rep))
    blocks.append({"type": "actions", "elements": buttons})
    return text, blocks


async def post_card(channel: str, thread_ts: str, rep: str, version: dict | None) -> None:
    text, blocks = card(rep, version)
    await post_to_slack(channel, thread_ts, text, blocks)


# ---------- buttons and pop-ups ----------

def may_act_as(user_id: str, rep: str) -> bool:
    """Admins act for any rep; a rep with a Slack ID in settings.REPS acts for themselves."""
    return rep in REPS and (is_admin(user_id) or REPS[rep]["slack_user_id"] == user_id)


def _click(payload: dict) -> tuple[str, dict] | None:
    """(rep, where to answer) for a click on a style card, or None if this user may not act."""
    rep = json.loads(payload["actions"][0].get("value") or "{}").get("rep", "")
    if not may_act_as(payload["user"]["id"], rep):
        return None
    message = payload["message"]
    return rep, {"channel": payload["channel"]["id"], "thread_ts": message.get("thread_ts") or message["ts"],
                 "message_ts": message["ts"], "rep": rep}


def without_buttons(payload: dict) -> list[dict]:
    """The clicked card's blocks minus its buttons, so a used card can't be clicked twice."""
    return [b for b in payload["message"].get("blocks", []) if b.get("type") != "actions"]


async def run_from_slack(where: dict, user_id: str, op: Callable[[], Awaitable[dict]], working: str,
                         freeze: list[dict] | None = None) -> None:
    """Background job for a click or pop-up: acknowledge at once, do the change, show the new card.

    A "⏳ working…" message is posted right away and then replaced by the new card (or the error),
    so there's never a silent wait. freeze: the clicked card's blocks without buttons (direct
    clicks); pop-ups leave the card as is, since the person may cancel one and come back to it.
    """
    channel, thread_ts = where["channel"], where["thread_ts"]
    if freeze is not None:
        await slack_api.update_message(channel, where["message_ts"], payload_text(freeze), freeze)
    status_ts = await slack_api.post_message(channel, thread_ts, f"⏳ {working}",
                                             [{"type": "context", "elements": [{"type": "mrkdwn", "text": f"⏳ {working}"}]}])
    run = await repo.start_run(where["rep"], user_id, channel, thread_ts, job="style")
    status = "succeeded"
    try:
        version = await op()
        await repo.mark_style(run, version.get("cost_usd", 0))
        text, blocks = card(where["rep"], version)
    except Exception as error:  # say what went wrong in the thread
        status = "failed"
        text = str(error) if isinstance(error, StyleError) else f"Sorry, the style notes change failed: {error}"
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
        print("Style error:", repr(error), flush=True)
    if status_ts:
        await slack_api.update_message(channel, status_ts, text, blocks)
    else:
        await post_to_slack(channel, thread_ts, text, blocks)
    await repo.finish_run(run, status)


def payload_text(blocks: list[dict]) -> str:
    """A notification text for re-posted blocks: the first line of text in them."""
    for block in blocks:
        text = block.get("text", {}).get("text") or next(
            (e.get("text") for e in block.get("elements", []) if isinstance(e, dict)), None)
        if text:
            return text.splitlines()[0][:150]
    return "Style notes"


def _modal(callback_id: str, title: str, where: dict, blocks: list[dict]) -> dict:
    return {"type": "modal", "callback_id": callback_id, "private_metadata": json.dumps(where),
            "title": {"type": "plain_text", "text": title}, "submit": {"type": "plain_text", "text": "Save"},
            "close": {"type": "plain_text", "text": "Cancel"}, "blocks": blocks}


def _text_input(block_id: str, label: str, initial: str = "", optional: bool = False, hint: str = "") -> dict:
    element = {"type": "plain_text_input", "action_id": "text", "multiline": True, "max_length": 3_000}
    if initial:
        element["initial_value"] = initial
    block = {"type": "input", "block_id": block_id, "optional": optional,
             "label": {"type": "plain_text", "text": label}, "element": element}
    return {**block, "hint": {"type": "plain_text", "text": hint}} if hint else block


SEED_PROMPTS = {
    "emails": ("Paste emails", "Paste 2-5 emails you've sent", "Your style is learned from these; their facts aren't kept."),
    "describe": ("Describe your style", "How do you write?", 'E.g. "short and warm, first name only, ask for a quick call"'),
}


async def _open_seed(payload: dict, source: str) -> None:
    click = _click(payload)
    if click is None:
        return
    title, label, hint = SEED_PROMPTS[source]
    await slack_api.open_modal(payload["trigger_id"], _modal(
        "style_seed", title, {**click[1], "source": source}, [_text_input("text", label, hint=hint)]))


@on_action("style_seed_emails")
async def handle_seed_emails(payload: dict, background: BackgroundTasks) -> None:
    await _open_seed(payload, "emails")


@on_action("style_seed_describe")
async def handle_seed_describe(payload: dict, background: BackgroundTasks) -> None:
    await _open_seed(payload, "describe")


@on_action("style_seed_template")
async def handle_seed_template(payload: dict, background: BackgroundTasks) -> None:
    click = _click(payload)
    if click is not None:
        rep, where = click
        background.add_task(run_from_slack, where, payload["user"]["id"], lambda: seed(rep, "template"),
                            f"Starting {rep}'s style notes from the template…", without_buttons(payload))


@on_submit("style_seed")
async def handle_seed_submit(payload: dict, background: BackgroundTasks) -> None:
    where = json.loads(payload["view"]["private_metadata"])
    if not may_act_as(payload["user"]["id"], where["rep"]):
        return
    text = payload["view"]["state"]["values"]["text"]["text"]["value"] or ""
    source = where.pop("source")
    what = "the emails you pasted" if source == "emails" else "your description"
    background.add_task(run_from_slack, where, payload["user"]["id"], lambda: seed(where["rep"], source, text),
                        f"Writing {where['rep']}'s style notes from {what} (about 10 seconds)…")


@on_action("style_edit")
async def handle_edit(payload: dict, background: BackgroundTasks) -> None:
    """Open the pop-up right away (3-second window) with the latest notes filled in."""
    click = _click(payload)
    if click is None:
        return
    rep, where = click
    now = await current(rep) if pool.ready() else None
    if now is None:
        return
    await slack_api.open_modal(payload["trigger_id"], _modal("style_edit", f"{rep}'s style notes", where, [
        _text_input("notes", "Style notes", now["notes"]),
        _text_input("locked", "🔒 Locked rules (one per line, never changed by learning)", now["locked_rules"],
                    optional=True),
    ]))


@on_submit("style_edit")
async def handle_edit_submit(payload: dict, background: BackgroundTasks) -> None:
    where = json.loads(payload["view"]["private_metadata"])
    if not may_act_as(payload["user"]["id"], where["rep"]):
        return
    values = payload["view"]["state"]["values"]
    notes = values["notes"]["text"]["value"] or ""
    locked = values["locked"]["text"]["value"] or ""
    background.add_task(run_from_slack, where, payload["user"]["id"],
                        lambda: save_manual(where["rep"], notes, locked), f"Saving {where['rep']}'s edits…")


@on_action("style_undo")
async def handle_undo(payload: dict, background: BackgroundTasks) -> None:
    click = _click(payload)
    if click is not None:
        rep, where = click
        background.add_task(run_from_slack, where, payload["user"]["id"], lambda: undo(rep),
                            "Undoing the last change…", without_buttons(payload))
