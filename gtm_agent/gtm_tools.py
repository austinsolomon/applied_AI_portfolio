"""GTM tools: the agent's way into the GTM graphs.

searchGoogleMaps runs steps 1-3 of the leadgen graph (configure, run, stop the Apify Google Maps
scraper) and returns the places as short lines the agent can repeat in Slack.

The graph code lives in gtm_agent_graphs/, next to gtm_agent/ in the repo and inside the
container at /app/gtm_agent_graphs (deploy.sh copies it in), so that folder goes on the import
path here.
"""

import asyncio
import os
import sys
from collections.abc import Callable
from pathlib import Path

from claude_agent_sdk import tool
from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
for graphs_dir in (HERE / "gtm_agent_graphs", HERE.parent / "gtm_agent_graphs"):
    if graphs_dir.is_dir():
        sys.path.insert(0, str(graphs_dir))
        break

from leadgen.apify_config import configure_apify  # noqa: E402
from leadgen.apify_run import ApifyResult, ApifyRunError, run_apify  # noqa: E402

# The Secret Manager secret and environment variable holding the Apify API token.
APIFY_TOKEN_ENV = "APIFY_API_KEY"


def text_result(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


class GoogleMapsInput(BaseModel):
    keyword: str = Field(description='What kind of business, e.g. "CFP financial planner"')
    location: str = Field(description='City or area, e.g. "Denver, CO"')


GOOGLE_MAPS_DESCRIPTION = """Find local businesses on Google Maps (Apify). Returns up to 10 places
with name, website, phone and address.
WHEN TO USE: someone asks for leads or businesses and has given both a business type and a
  location.
WHEN NOT TO USE: the business type or the location is missing; ask for it first.
COST: real money, capped at $0.50 per call. Call it once per request; don't retry on failure."""


def format_result(keyword: str, location: str, result: ApifyResult) -> str:
    """The places as numbered lines, plus the run's status and cost."""
    header = f'Google Maps: {len(result.places)} places for "{keyword}" in {location} (${result.cost_usd:.2f}, run {result.status}).'
    lines = []
    for n, place in enumerate(result.places, 1):
        details = " · ".join(part for part in (place.website, place.phone, place.address) if part)
        lines.append(f"{n}. {place.name}" + (f" · {details}" if details else ""))
    return "\n".join([header, *lines]) if lines else header + "\nNo places found."


def default_client():
    """The real Apify client, built from the token in the environment."""
    from apify_client import ApifyClient

    token = os.environ.get(APIFY_TOKEN_ENV, "").strip()
    if not token:
        raise ApifyRunError(f"{APIFY_TOKEN_ENV} is not set, so Apify can't be called.")
    return ApifyClient(token, max_retries=0)


def create_google_maps_tool(make_client: Callable = default_client):
    """Build searchGoogleMaps. make_client is swapped for a fake in tests."""

    async def search_google_maps(args: dict) -> dict:
        inp = GoogleMapsInput.model_validate(args)
        try:
            config = configure_apify(inp.keyword, inp.location)
            # The Apify client is synchronous; run it in a thread so the server stays responsive.
            result = await asyncio.to_thread(run_apify, config, make_client())
        except (ValueError, ApifyRunError) as error:
            return text_result(f"Google Maps search didn't run: {error}")
        return text_result(format_result(config.keyword, config.location, result))

    return tool("searchGoogleMaps", GOOGLE_MAPS_DESCRIPTION, GoogleMapsInput.model_json_schema())(search_google_maps)
