"""The outreach graph: one email draft per lead, reviewed one card at a time, learning from edits.

    load_rep ── no style notes ──▶ ask_to_seed ─▶ END
       ▼
    pick_leads (leads with an email, table order) ── none ──▶ END
       ▼
    draft_next  (homepage → 1 detail → 1 Claude call) ◀──────────┐
       ▼                                                        │
    show_card   (post the card, or update it in place) ◀────┐   │
       ▼                                                    │   │
    wait_for_decision  ⏸ interrupt(): the batch waits here  │   │
       │ resumed by a click (gtm_agent/outreach.py)         │   │
       ▼                                                    │   │
    record_decision                                         │   │
       ├─ back ─────────── previous card reopens ───────────┤   │
       ├─ edit ─▶ learn_style (new style version) ─┐        │   │
       ├─ approve / skip ──────────────────────────┤        │   │
       ├─ approve all ─▶ approve_rest (draft + approve every remaining lead) ─▶ summary
       │                                more leads? ─ yes ──────┘
       ▼                                     │ no
    summary ─▶ END  ◀────────────────────────┘

One draft per lead, written with the latest notes, so an edit's learning shapes every later draft.
While a card waits, the next lead's draft is written in the background (the prefetch, started by
gtm_agent/outreach_runner.py), so Approve and Skip show the next card at once; after an edit
that prefetched draft is outdated, and draft_next discards and rewrites it. Back goes one step: the current (undecided) draft is dropped, the
previous card reopens, and if that draft had been edited, the version learned from it is undone
(a re-edit learns again). The batch's state lives in LangGraph's Postgres checkpointer, keyed by
the outreach run id (thread_id), so a card can wait for hours and survives restarts.

Everything outside the graph (database, Slack, Claude) comes in as config["configurable"]["deps"],
an object with the methods used below (gtm_agent/outreach.py builds it; tests pass fakes).
"""

import asyncio
from difflib import SequenceMatcher
from typing import TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .card import card_blocks, summary_blocks, summary_text
from .draft import write_draft
from .learn import learn_from_edit


class OutreachState(TypedDict, total=False):
    run_id: int            # the outreach run (also the LangGraph thread_id)
    parent_run_id: int     # the leadgen run whose leads are drafted
    rep: str
    channel: str
    thread_ts: str
    leads: list[dict]      # leads with an email, in table order
    no_email: int
    position: int          # index into leads of the card on screen
    style_start: int       # style version when the batch started
    card_ts: str | None
    draft: dict | None     # the draft on the card
    decision: dict | None  # the click that resumed the graph
    next: str              # where record_decision goes next


def _deps(config: RunnableConfig):
    return config["configurable"]["deps"]


async def load_rep(state: OutreachState, config: RunnableConfig) -> dict:
    style = await _deps(config).current_style(state["rep"])
    return {"style_start": style["version"] if style else 0}


async def ask_to_seed(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    await deps.ask_to_seed(state["channel"], state["thread_ts"], state["rep"], state.get("card_ts"))
    await deps.finish(state["run_id"], "succeeded")
    return {}


async def pick_leads(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    leads = await deps.leads(state["parent_run_id"])
    with_email = [lead for lead in leads if lead.get("email")]
    no_email = len(leads) - len(with_email)
    await deps.set_counts(state["run_id"], len(with_email), no_email)
    if not with_email:
        await deps.say(state["channel"], state["thread_ts"], state.get("card_ts"),
                       f"None of these {len(leads)} leads has an email, so there's nothing to draft.")
        await deps.finish(state["run_id"], "succeeded")
    return {"leads": with_email, "no_email": no_email, "position": 0}


async def write_draft_at(state: OutreachState, deps, position: int, style: dict) -> dict:
    """The draft for this position, written with the given style notes.

    A saved draft is reused (the prefetch wrote it, or the batch resumed after a crash) unless it
    is still undecided and was written with older notes, e.g. a prefetch made before an edit taught
    the notes something: that one is discarded (counted in runs.discarded_drafts) and rewritten.
    """
    existing = await deps.get_draft(state["run_id"], position)
    if existing and (existing.get("decision") or existing["style_version"] == style["version"]):
        return existing
    if existing:
        await deps.discard_draft(state["run_id"], existing["id"])
    lead = state["leads"][position]
    homepage = await deps.fetch_homepage(lead.get("website"))
    email, cost = await write_draft(lead, style["notes"], style["locked_rules"], homepage, deps.write)
    return await deps.save_draft(state["run_id"], lead["id"], position, style["version"], email.detail,
                                 email.subject, email.body, cost)


async def draft_next(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    style = await deps.current_style(state["rep"])
    return {"draft": await write_draft_at(state, deps, state["position"], style)}


BULK_AT_ONCE = 3  # drafts written side by side by "Approve all"


async def approve_rest(state: OutreachState, config: RunnableConfig) -> dict:
    """"Approve all": every remaining lead gets a draft (latest notes, a few at a time), approved
    without review. They're never shown, so shown_at stays empty and the scorecard can tell them apart."""
    deps = _deps(config)
    style = await deps.current_style(state["rep"])
    gate = asyncio.Semaphore(BULK_AT_ONCE)

    async def one(position: int) -> None:
        async with gate:
            draft = await write_draft_at(state, deps, position, style)
            await deps.record_decision(draft["id"], "approved", draft["subject"], draft["first_body"], 0)

    await asyncio.gather(*(one(p) for p in range(state["position"] + 1, len(state["leads"]))))
    return {}


async def show_card(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    position, draft = state["position"], state["draft"]
    previous = await deps.get_draft(state["run_id"], position - 1) if position else None
    text, blocks = card_blocks(state["run_id"], state["rep"], draft, state["leads"][position], position + 1,
                               len(state["leads"]), previous)
    card_ts = state.get("card_ts")
    if card_ts:
        await deps.update_card(state["channel"], card_ts, text, blocks)
    else:
        card_ts = await deps.post_card(state["channel"], state["thread_ts"], text, blocks)
        await deps.set_card_ts(state["run_id"], card_ts)
    await deps.mark_shown(draft["id"])
    return {"card_ts": card_ts}


async def wait_for_decision(state: OutreachState) -> dict:
    return {"decision": interrupt({"draft_id": state["draft"]["id"]})}


def edit_distance(before: str, after: str) -> float:
    """0 = unchanged, 1 = completely rewritten (character level)."""
    return 1 - SequenceMatcher(None, before or "", after or "").ratio()


async def record_decision(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    decision, draft, position = state["decision"] or {}, state["draft"], state["position"]
    action = decision.get("action")
    if decision.get("draft_id") != draft["id"]:
        return {"next": "show"}  # a click on an older card: show the current one again
    if action == "back":
        if position == 0 or draft.get("decision"):
            return {"next": "show"}  # nothing before card 1; Back goes one step only
        if draft.get("decision") is None:
            await deps.discard_draft(state["run_id"], draft["id"])
        previous = await deps.get_draft(state["run_id"], position - 1)
        if previous.get("decision") == "edited":
            await deps.undo_learning(state["rep"], previous)
        return {"position": position - 1, "draft": previous, "next": "show"}
    if action in ("approve", "approve_all"):
        await deps.record_decision(draft["id"], "approved", draft["subject"], draft["first_body"], 0)
        if action == "approve_all" and state["position"] + 1 < len(state["leads"]):
            return {"next": "approve_rest"}
    elif action == "skip":
        await deps.record_decision(draft["id"], "skipped", None, None, 0)
    elif action == "edit":
        subject, body = decision.get("subject") or draft["subject"], decision.get("body") or draft["first_body"]
        if subject.strip() == draft["subject"].strip() and body.strip() == draft["first_body"].strip():
            # Saved without changing anything: that's an approval, and there's nothing to learn.
            await deps.record_decision(draft["id"], "approved", draft["subject"], draft["first_body"], 0)
        else:
            await deps.record_decision(draft["id"], "edited", subject, body, edit_distance(draft["first_body"], body))
            return {"next": "learn"}
    else:
        return {"next": "show"}
    return {"next": _after(state)}


def _after(state: OutreachState) -> str:
    return "draft" if state["position"] + 1 < len(state["leads"]) else "summary"


async def learn_style(state: OutreachState, config: RunnableConfig) -> dict:
    """One Claude call: the edit becomes a new 'learned' style version before the next draft."""
    deps = _deps(config)
    decision, draft = state["decision"], state["draft"]
    style = await deps.current_style(state["rep"])
    learned, cost = await learn_from_edit(style["notes"], style["locked_rules"], draft,
                                          decision.get("subject") or draft["subject"],
                                          decision.get("body") or draft["first_body"], deps.write)
    if learned.changed and learned.notes.strip():
        await deps.save_learned(state["rep"], learned.notes, style["locked_rules"], learned.reason, draft["id"], cost)
    await deps.add_run_cost(state["run_id"], cost)
    return {"next": _after(state)}


async def advance(state: OutreachState) -> dict:
    return {"position": state["position"] + 1}


async def summary(state: OutreachState, config: RunnableConfig) -> dict:
    deps = _deps(config)
    counts = await deps.decision_counts(state["run_id"])
    style = await deps.current_style(state["rep"])
    learned = await deps.learned_count(state["run_id"])
    unreviewed = await deps.unreviewed(state["run_id"])
    text = summary_text(state["rep"], counts, len(state["leads"]), state.get("no_email", 0),
                        state.get("style_start", 0), style["version"] if style else 0, learned, unreviewed)
    card, drafts_table = summary_blocks(text, state["rep"], counts, len(state["leads"]), state.get("no_email", 0),
                                        state.get("style_start", 0), style["version"] if style else 0, learned,
                                        unreviewed, await deps.batch_drafts(state["run_id"]))
    await deps.update_card(state["channel"], state["card_ts"], text, card)
    if drafts_table:  # Slack allows one table per message, so the drafts go right below
        await deps.post(state["channel"], state["thread_ts"], f"Drafts for {state['rep']}", drafts_table)
    await deps.finish(state["run_id"], "succeeded")
    return {}


def build_graph(checkpointer=None):
    graph = StateGraph(OutreachState)
    for name, node in [("load_rep", load_rep), ("ask_to_seed", ask_to_seed), ("pick_leads", pick_leads),
                       ("draft_next", draft_next), ("show_card", show_card),
                       ("wait_for_decision", wait_for_decision), ("record_decision", record_decision),
                       ("learn_style", learn_style), ("approve_rest", approve_rest), ("advance", advance),
                       ("summary", summary)]:
        graph.add_node(name, node)
    graph.add_edge(START, "load_rep")
    graph.add_conditional_edges("load_rep", lambda s: "pick_leads" if s["style_start"] else "ask_to_seed")
    graph.add_edge("ask_to_seed", END)
    graph.add_conditional_edges("pick_leads", lambda s: "draft_next" if s["leads"] else END)
    graph.add_edge("draft_next", "show_card")
    graph.add_edge("show_card", "wait_for_decision")
    graph.add_edge("wait_for_decision", "record_decision")
    routes = {"show": "show_card", "learn": "learn_style", "draft": "advance", "summary": "summary",
              "approve_rest": "approve_rest"}
    graph.add_conditional_edges("record_decision", lambda s: routes[s["next"]])
    graph.add_conditional_edges("learn_style", lambda s: routes[s["next"]])
    graph.add_edge("advance", "draft_next")
    graph.add_edge("approve_rest", "summary")
    graph.add_edge("summary", END)
    return graph.compile(checkpointer=checkpointer)
