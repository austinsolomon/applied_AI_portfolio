"""The leadgen graph: every lead request from the agent runs through here.

The agent never picks steps. It hands over one request (what, where, which sources, how many)
and the graph decides which steps run:

    route ─┬─▶ apify_configure ─▶ apify_run ─┐
           │                                 ▼
           └────────────────────────────▶ deliver ─▶ END

  route            check the request, pick the sources (default: Apify)
  apify_configure  step 1: Apify settings and caps (apify_config.py)
  apify_run        steps 2-3: run, and stop it if it overruns (apify_run.py)
  deliver          post the leads as a Slack table, tagged by source, in the thread

New steps (Exa, merge, dedupe, Salesforce) are new nodes and new routing rules here, not new
tools for the agent.

Outside services come in through the run's config, so tests pass fakes:
  config["configurable"]["apify_client"]  a function returning an Apify client
  config["configurable"]["post"]          async post(channel, thread_ts, text, blocks=None)
"""

import asyncio
import operator
from typing import Annotated, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from .apify_config import ApifyRunConfig, configure_apify
from .apify_run import ApifyRunError, run_apify
from .deliver import format_leads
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
    # Filled in as the graph runs. `operator.add` means each node's list is appended, so every
    # source can add its leads, costs and errors.
    apify_config: ApifyRunConfig | None
    leads: Annotated[list[Lead], operator.add]
    costs: Annotated[list[tuple[str, float]], operator.add]
    errors: Annotated[list[str], operator.add]


def route(state: LeadgenState) -> dict:
    """Pick the sources to run. Unknown ones are reported, not run."""
    asked = state.get("sources") or DEFAULT_SOURCES
    sources = [s for s in asked if s in SOURCES]
    errors = [f"{s} isn't available yet" for s in asked if s not in SOURCES]
    return {"sources": sources, "errors": errors}


def after_route(state: LeadgenState) -> str:
    return "apify_configure" if "apify" in state["sources"] else "deliver"


def apify_configure(state: LeadgenState) -> dict:
    """Step 1: build the Apify settings. Bad input is reported and the run is skipped."""
    try:
        config = configure_apify(state.get("keyword", ""), state.get("location", ""), state.get("count", 10))
    except ValueError as error:
        return {"apify_config": None, "errors": [f"Google Maps: {error}"]}
    return {"apify_config": config}


async def apify_run(state: LeadgenState, config: RunnableConfig) -> dict:
    """Steps 2-3: run Apify (stopping it if it overruns) and map its places to leads."""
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


async def deliver(state: LeadgenState, config: RunnableConfig) -> dict:
    """Post the leads as a table (or what went wrong) in the Slack thread the request came from."""
    text, blocks = format_leads(state.get("keyword", ""), state.get("location", ""), state.get("leads", []),
                                state.get("costs", []), state.get("errors", []))
    await config["configurable"]["post"](state["channel"], state["thread_ts"], text, blocks=blocks)
    return {}


def build_graph():
    graph = StateGraph(LeadgenState)
    graph.add_node("route", route)
    graph.add_node("apify_configure", apify_configure)
    graph.add_node("apify_run", apify_run)
    graph.add_node("deliver", deliver)
    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", after_route, ["apify_configure", "deliver"])
    graph.add_edge("apify_configure", "apify_run")
    graph.add_edge("apify_run", "deliver")
    graph.add_edge("deliver", END)
    return graph.compile()


leadgen_graph = build_graph()
