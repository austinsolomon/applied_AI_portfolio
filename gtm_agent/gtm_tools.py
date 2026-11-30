"""GTM tools: the agent's handoffs to the GTM graphs.

There is one tool per graph, not one per step. For anything leadgen-related the agent calls
`leadgen` once; the graph (gtm_agent_graphs/leadgen/graph.py) decides which steps run and posts
the results in the Slack thread itself:

    agent ── leadgen(keyword, location, sources?, count?) ──▶ "Started…"  (agent is done)
                    │
                    └─▶ leadgen graph (background) ──▶ results posted in the thread

The graph code lives in gtm_agent_graphs/, next to gtm_agent/ in the repo and inside the
container at /app/gtm_agent_graphs (deploy.sh copies it in), so that folder goes on the import
path here.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable

from claude_agent_sdk import tool
from pydantic import BaseModel, Field

from db import repo
from request_context import actor, persona, reply, run_id, slack_thread

import graphs_path  # noqa: F401,E402  puts gtm_agent_graphs/ on the import path

from leadgen.apify_run import ApifyRunError  # noqa: E402
from leadgen.graph import leadgen_graph  # noqa: E402
from leadgen.schema import DEFAULT_SOURCES, SOURCES  # noqa: E402

# The Secret Manager secrets (and environment variables) holding the provider keys.
APIFY_TOKEN_ENV = "APIFY_API_KEY"
EXA_KEY_ENV = "EXA_API_KEY"

# Running graphs. asyncio keeps only weak references to tasks, so they're held here until done.
_running: set[asyncio.Task] = set()


def text_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


class LeadgenInput(BaseModel):
    keyword: str = Field(description='What kind of business, e.g. "CFP financial planner" or "dentists"')
    location: str = Field(description='City or area, e.g. "Denver, CO"')
    sources: list[str] | None = Field(
        default=None,
        description=f"Optional. Which sources to search: {', '.join(SOURCES)}. Leave out to use the default (all of them: {', '.join(DEFAULT_SOURCES)}). "
        '"apify" is Google Maps and "exa" is web search; name just one only when the person asks for that source specifically.',
    )
    count: int | None = Field(default=None, description="Optional. Leads per source, 1-50. Default 10.")


LEADGEN_DESCRIPTION = """Start the leadgen pipeline: finds businesses (Google Maps and Exa web search, duplicates merged) and posts them as a table in this Slack thread.
WHEN TO USE: ANY request about leads, prospects, or finding businesses (big or small: "source 20
  leads", "check Google Maps for dentists in Boulder", "find me CFPs in Denver"). Call it ONCE per
  request; the pipeline picks its own steps.
WHEN NOT TO USE: the business type or the location is missing; ask for it first, in one short message.
DO NOT: search for leads with any other tool, or call this again to "check" a run.
RETURNS: right away, once the run has started. The pipeline posts the leads in this thread itself
  (usually 1-2 minutes), so tell the person it has started and stop. COST: real money, capped."""


def default_apify_client():
    """The real Apify client, built from the key. Called inside the graph, when Apify runs."""
    from apify_client import ApifyClient

    token = os.environ.get(APIFY_TOKEN_ENV, "").strip()
    if not token:
        raise ApifyRunError(f"{APIFY_TOKEN_ENV} is not set, so Apify can't be called.")
    return ApifyClient(token, max_retries=0)


def default_exa_post(url: str, body: dict) -> dict:
    """One Exa API call with the key from the environment. Called inside the graph, when Exa runs."""
    import httpx

    from leadgen.exa_source import ExaRunError

    key = os.environ.get(EXA_KEY_ENV, "").strip()
    if not key:
        raise ExaRunError(f"{EXA_KEY_ENV} is not set, so Exa can't be called.")
    response = httpx.post(url, json=body, headers={"x-api-key": key}, timeout=60)
    if response.status_code >= 400:
        raise ExaRunError(f"Exa returned HTTP {response.status_code}")
    return response.json()


def default_post():
    from slack_events import post_to_slack

    return post_to_slack


async def save_leadgen(state: dict) -> None:
    """The graph's save step: counts, costs and leads for this request's runs row."""
    await repo.save_leadgen_result(state.get("run_id"), state.get("unique_leads", []), state.get("costs", []),
                                   state.get("merged", 0))


async def run_leadgen(state: dict, apify_client: Callable, post: Callable[..., Awaitable[None]],
                      exa_post: Callable[[str, dict], dict] = default_exa_post,
                      save: Callable[[dict], Awaitable[None]] = save_leadgen) -> None:
    """Run the graph to the end. If it crashes, say so in the thread instead of going quiet."""
    try:
        await leadgen_graph.ainvoke(state, {"configurable": {"apify_client": apify_client, "exa_post": exa_post,
                                                             "post": post, "save": save}})
    except Exception as error:  # report any failure to the person who asked
        print("Leadgen error:", repr(error), flush=True)
        await post(state["channel"], state["thread_ts"], f"Sorry, the leadgen run failed: {error}")


def create_leadgen_tool(apify_client: Callable = default_apify_client, post: Callable | None = None,
                        exa_post: Callable = default_exa_post):
    """Build the leadgen handoff. apify_client, exa_post and post are swapped for fakes in tests."""

    async def leadgen(args: dict) -> dict:
        inp = LeadgenInput.model_validate(args)
        thread = slack_thread.get()
        if thread is None:
            return text_result("Leadgen can only run from Slack: there's no Slack thread to post results to.")
        channel, thread_ts = thread
        state = {
            "keyword": inp.keyword.strip(),
            "location": inp.location.strip(),
            "sources": inp.sources or DEFAULT_SOURCES,
            "count": inp.count or 10,
            "channel": channel,
            "thread_ts": thread_ts,
            "persona": persona.get(),
            "run_id": run_id.get(),
        }
        await repo.mark_leadgen(state["run_id"], state["keyword"], state["location"], state["sources"])
        task = asyncio.create_task(run_leadgen(state, apify_client, post or default_post(), exa_post))
        _running.add(task)
        task.add_done_callback(_running.discard)
        for_whom = "" if state["persona"] == "admin" else f" for {state['persona']}"
        return text_result(
            f'Started a leadgen run{for_whom}: {", ".join(state["sources"])} for "{state["keyword"]}" in {state["location"]}, '
            f'{state["count"]} per source. The results will be posted in this thread (usually 1-2 minutes).'
        )

    return tool("leadgen", LEADGEN_DESCRIPTION, LeadgenInput.model_json_schema())(leadgen)


# ---------- style notes ----------

STYLE_ACTIONS = ("show", "compare", "seed", "change", "lock", "undo")


class StyleInput(BaseModel):
    action: str = Field(description="show | compare | seed | change | lock | undo")
    text: str | None = Field(
        default=None,
        description="seed: the rep's description of their style, or emails they pasted. change: what to change, "
                    "in their words. lock: the rule to lock. compare: the two version numbers, e.g. \"1 4\" "
                    "(leave out to compare the first version with the latest). Leave out for show and undo.")
    source: str | None = Field(default=None, description='seed only: "describe" (default), "emails" or "template".')


STYLE_DESCRIPTION = """Show or update the rep's email style notes (the versioned instructions outreach drafts are written from).
WHEN TO USE: anything about style notes or how the rep's emails should sound: "show my style
  notes" (show), "here's how I write: …" or pasted emails (seed), "make my emails shorter" (change),
  "lock: always sign off with 'Best, A'" (lock), "undo my last style change" (undo), "compare v1 and
  v2" / "what changed in my notes" / "what have you learned" (compare).
DO NOT: write or rewrite the notes yourself, or repeat them in your answer.
RETURNS: once done. It posts the notes card (with Edit / Undo buttons) in this thread itself, and
  the card is the whole reply: your closing text is not shown, so keep it to a word."""


def create_style_tool(post: Callable | None = None):
    """Build the style notes handoff. post is swapped for a fake in tests."""
    import style

    async def style_tool(args: dict) -> dict:
        inp = StyleInput.model_validate(args)
        thread = slack_thread.get()
        if thread is None:
            return text_result("Style notes can only be used from Slack.")
        if inp.action not in STYLE_ACTIONS:
            return text_result(f"Unknown action {inp.action!r}; use one of: {', '.join(STYLE_ACTIONS)}.")
        rep, text = persona.get(), (inp.text or "").strip()
        await repo.mark_style(run_id.get())
        if inp.action == "compare":
            try:
                text_line, blocks = await style.compare(rep, text)
            except style.StyleError as error:
                return text_result(str(error))
            await (post or default_post())(*thread, text_line, blocks)
            if (state := reply.get()) is not None:
                state["posted"] = True
            return text_result(f"Posted in the thread: {text_line}")
        try:
            if inp.action == "show":
                version = await style.current(rep)
            elif inp.action == "seed":
                version = await style.seed(rep, inp.source or "describe", text)
            elif inp.action == "change":
                version = await style.change(rep, text)
            elif inp.action == "lock":
                version = await style.lock(rep, text)
            else:
                version = await style.undo(rep)
        except style.StyleError as error:
            return text_result(str(error))
        if version and version.get("cost_usd"):
            await repo.mark_style(run_id.get(), version["cost_usd"])
        text_line, blocks = style.card(rep, version)
        await (post or default_post())(*thread, text_line, blocks)
        if (state := reply.get()) is not None:
            state["posted"] = True  # the card is the reply; the agent's closing line isn't posted
        return text_result(f"Posted in the thread: {text_line}")

    return tool("style", STYLE_DESCRIPTION, StyleInput.model_json_schema())(style_tool)


# ---------- outreach ----------

class OutreachInput(BaseModel):
    run_id: int | None = Field(default=None, description="Optional. The leadgen run to draft for; leave out to "
                                                         "use the latest leads table in this thread.")


OUTREACH_DESCRIPTION = """Start drafting outreach emails for a leads table: one draft per lead with an email, reviewed one card at a time in this thread (Approve / Edit / Skip / Back), learning the rep's style from edits.
WHEN TO USE: "draft outreach", "write emails to these leads", "start outreach for repA".
WHEN NOT TO USE: there's no leads table in this thread yet; run leadgen first.
DO NOT: write the emails yourself.
RETURNS: right away. The first card appears in this thread in about 10-20 seconds; tell the person
  it has started and stop."""


def create_outreach_tool(start: Callable | None = None):
    """Build the outreach handoff. start is swapped for a fake in tests."""

    async def outreach(args: dict) -> dict:
        import outreach_runner

        inp = OutreachInput.model_validate(args)
        thread = slack_thread.get()
        if thread is None:
            return text_result("Outreach can only run from Slack.")
        channel, thread_ts = thread
        parent = await (repo.leadgen_run(inp.run_id) if inp.run_id else repo.latest_leadgen_run(channel, thread_ts))
        if parent is None:
            return text_result("There's no saved leads table in this thread to draft for. Find leads first.")
        rep = persona.get()
        (start or outreach_runner.start_in_background)(parent["id"], rep, None, channel, thread_ts,
                                                       request_run_id=run_id.get())
        for_whom = "" if rep == "admin" else f" for {rep}"
        return text_result(f"Started drafting outreach{for_whom} from leads run {parent['id']}. "
                           "The first card appears in this thread shortly.")

    return tool("outreach", OUTREACH_DESCRIPTION, OutreachInput.model_json_schema())(outreach)


# ---------- scorecard ----------

class ScorecardInput(BaseModel):
    days: int | None = Field(default=None, description="Optional. How many days back, 1-90. Default 7.")


SCORECARD_DESCRIPTION = """Post the GTM agent's scorecard in this thread: volume, usage, quality, time saved, outcomes, cost, and learning by style version.
WHEN TO USE: "scorecard", "how is the agent doing", "show me the metrics / stats this week".
RETURNS: once posted; the card is the whole reply. Admins only."""


def create_scorecard_tool(post: Callable | None = None):
    async def scorecard_tool(args: dict) -> dict:
        import scorecard
        from slack_events import is_admin

        inp = ScorecardInput.model_validate(args)
        thread = slack_thread.get()
        if thread is None:
            return text_result("The scorecard can only be posted from Slack.")
        if not is_admin(actor.get() or ""):
            return text_result("The scorecard is for admins only.")
        days = min(max(inp.days or 7, 1), 90)
        text_line, main, learning = scorecard.card(await scorecard.gather(days))
        send = post or default_post()
        await send(*thread, text_line, main)
        await send(*thread, "Learning by style version", learning)  # one table per Slack message
        if (state := reply.get()) is not None:
            state["posted"] = True
        return text_result(f"Posted in the thread: {text_line}")

    return tool("scorecard", SCORECARD_DESCRIPTION, ScorecardInput.model_json_schema())(scorecard_tool)
