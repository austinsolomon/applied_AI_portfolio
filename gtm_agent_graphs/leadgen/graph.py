"""The leadgen graph: every lead request from the agent runs through here.

The agent never picks steps. It hands over one request (what, where, which sources, how many)
and the graph decides which steps run. Both sources run side by side by default:

    route ─┬─▶ apify_configure ─▶ apify_run ─┐
           │                                 ├─▶ dedupe ─▶ save_leads ─▶ deliver ─▶ END
           ├─▶ exa_configure ───▶ exa_run ───┘
           │
           └─ no valid source ──────────────▶ dedupe

  route            check the request, pick the sources (default: apify and exa)
  apify_configure  Google Maps step 1: Apify settings and caps (apify_config.py)
  apify_run        Google Maps steps 2-3: run, stop it if it overruns (apify_run.py)
  exa_configure    Exa step 1: the search query and settings (exa_source.py)
  exa_run          Exa step 2: one search; email and phone read from page text
  dedupe           one row per business: same email or same phone → merged (dedupe.py)
  save_leads       record counts, costs and leads in the database (skipped without one)
  deliver          post the leads as a Slack table, tagged by source, in the thread

Both lanes are two steps long, so LangGraph runs them in the same super-steps and dedupe runs
once, after both. If only one source is asked for, dedupe runs after that lane.

Outside services come in through the run's config, so tests pass fakes:
  config["configurable"]["apify_client"]  a function returning an Apify client
  config["configurable"]["exa_post"]      post(url, body) -> dict, an Exa API call
  config["configurable"]["post"]          async post(channel, thread_ts, text, blocks=None)
  config["configurable"]["save"]          async save(state), optional: records the result
"""

import asyncio
import operator
from typing import Annotated, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from .apify_config import ApifyRunConfig, configure_apify
from .apify_run import ApifyRunError, run_apify
from .dedupe import dedupe as dedupe_leads
from .deliver import format_leads
from .exa_source import ExaRunError, ExaSearchConfig, configure_exa, run_exa
from .schema import DEFAULT_SOURCES, SOURCES, Lead


class LeadgenState(TypedDict, total=False):
    # The request, as the agent filled it in.
    keyword: str
    location: str
    sources: list[str]
    count: int
    # Where to post the results.
    channel: str
    thread_ts: str
    persona: str  # the rep this run is for: admin, repA or repB
    run_id: int | None  # the runs row recording this request (None without a database)
    # Filled in as the graph runs. `operator.add` means each node's list is appended, so every
    # source can add its leads, costs and errors.
    apify_config: ApifyRunConfig | None
    exa_config: ExaSearchConfig | None
    leads: Annotated[list[Lead], operator.add]
    costs: Annotated[list[tuple[str, float]], operator.add]
    errors: Annotated[list[str], operator.add]
    # Set by dedupe: the final rows and how many duplicates were merged away.
    unique_leads: list[Lead]
    merged: int
    saved: bool  # the leads are in the database, so [Draft outreach] can find them


def route(state: LeadgenState) -> dict:
    """Pick the sources to run. Unknown ones are reported, not run."""
    asked = state.get("sources") or DEFAULT_SOURCES
    sources = [s for s in asked if s in SOURCES]
    errors = [f"{s} isn't available yet" for s in asked if s not in SOURCES]
    return {"sources": sources, "errors": errors}


def after_route(state: LeadgenState) -> list[str]:
    """One lane per requested source; they run in parallel. No valid source: straight to dedupe."""
    lanes = [f"{s}_configure" for s in SOURCES if s in state["sources"]]
    return lanes or ["dedupe"]


def apify_configure(state: LeadgenState) -> dict:
    """Google Maps step 1. Bad input is reported and Apify is skipped."""
    try:
        config = configure_apify(state.get("keyword", ""), state.get("location", ""), state.get("count", 10))
    except ValueError as error:
        return {"apify_config": None, "errors": [f"Google Maps: {error}"]}
    return {"apify_config": config}


async def apify_run(state: LeadgenState, config: RunnableConfig) -> dict:
    """Google Maps steps 2-3: run Apify (stopping it if it overruns) and map its places to leads."""
    run_config = state.get("apify_config")
    if run_config is None:
        return {}
    try:
        client = config["configurable"]["apify_client"]()
        # The Apify client blocks while it waits; run it off the event loop.
        result = await asyncio.to_thread(run_apify, run_config, client)
    except ApifyRunError as error:
        return {"errors": [f"Google Maps: {error}"]}
    leads = [
        Lead("apify", p.name, p.website, p.phone, p.address, p.city, p.category, p.maps_url)
        for p in result.places
    ]
    return {"leads": leads, "costs": [("apify", result.cost_usd)]}


def exa_configure(state: LeadgenState) -> dict:
    """Exa step 1. Bad input is reported and Exa is skipped."""
    try:
        config = configure_exa(state.get("keyword", ""), state.get("location", ""), state.get("count", 10))
    except ValueError as error:
        return {"exa_config": None, "errors": [f"Exa: {error}"]}
    return {"exa_config": config}


async def exa_run(state: LeadgenState, config: RunnableConfig) -> dict:
    """Exa step 2: one search; results become leads tagged exa."""
    search = state.get("exa_config")
    if search is None:
        return {}
    try:
        result = await asyncio.to_thread(run_exa, search, config["configurable"]["exa_post"])
    except ExaRunError as error:
        return {"errors": [f"Exa: {error}"]}
    return {"leads": result.leads, "costs": [("exa", result.cost_usd)]}


def dedupe(state: LeadgenState) -> dict:
    """One row per business: leads with the same email or phone are merged (source "apify+exa")."""
    unique, merged = dedupe_leads(state.get("leads", []))
    return {"unique_leads": unique, "merged": merged}


async def save_leads(state: LeadgenState, config: RunnableConfig) -> dict:
    """Record the result (counts, costs, leads). A failure is a ⚠️ line; the table still posts."""
    save = config["configurable"].get("save")
    if save is None:
        return {}
    try:
        await save(state)
    except Exception as error:
        return {"errors": [f"Couldn't save this run: {type(error).__name__}"]}
    return {"saved": state.get("run_id") is not None}


async def deliver(state: LeadgenState, config: RunnableConfig) -> dict:
    """Post the leads as a table (or what went wrong) in the Slack thread the request came from."""
    text, blocks = format_leads(state.get("keyword", ""), state.get("location", ""), state.get("unique_leads", []),
                                state.get("costs", []), state.get("errors", []), state.get("merged", 0),
                                state.get("persona", "admin"), state.get("run_id") if state.get("saved") else None)
    await config["configurable"]["post"](state["channel"], state["thread_ts"], text, blocks=blocks)
    return {}


def build_graph():
    graph = StateGraph(LeadgenState)
    graph.add_node("route", route)
    graph.add_node("apify_configure", apify_configure)
    graph.add_node("apify_run", apify_run)
    graph.add_node("exa_configure", exa_configure)
    graph.add_node("exa_run", exa_run)
    graph.add_node("dedupe", dedupe)
    graph.add_node("save_leads", save_leads)
    graph.add_node("deliver", deliver)
    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", after_route, ["apify_configure", "exa_configure", "dedupe"])
    graph.add_edge("apify_configure", "apify_run")
    graph.add_edge("exa_configure", "exa_run")
    graph.add_edge("apify_run", "dedupe")
    graph.add_edge("exa_run", "dedupe")
    graph.add_edge("dedupe", "save_leads")
    graph.add_edge("save_leads", "deliver")
    graph.add_edge("deliver", END)
    return graph.compile()


leadgen_graph = build_graph()
