"""Steps 2 and 3 of the leadgen graph: run the Apify Google Maps scraper, and stop it if needed.

run_apify(config, client):
  1. start   the actor with the settings from step 1 (apify_config.py), including Apify's caps
  2. wait    check the run every few seconds until it finishes or our deadline passes
  3. stop    if it's still running at the deadline, abort it (our safety net on top of Apify's caps)
  4. read    up to config.max_places places from the run's results
  5. return  the places, the run's status, and what it cost

The Apify client is passed in, so tests use a fake one and never spend money. The polling loop
follows the shipped pipeline (past_builds/leadgen_pipeline_agents/src/leadgen/sourcing_maps.py).
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .apify_config import ACTOR, ApifyRunConfig

# Apify's final run states. Anything else (READY, RUNNING, …) means the run isn't done.
FINISHED = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
POLL_SECONDS = 5
# Give Apify's own timeout a little room to fire before we abort the run ourselves.
DEADLINE_MARGIN_SECONDS = 30


class ApifyRunError(Exception):
    """The run failed or returned nothing usable. Messages name the run, never the token."""


@dataclass(frozen=True)
class ApifyPlace:
    """The fields we keep from one Google Maps result."""

    name: str
    website: str | None
    phone: str | None
    address: str | None
    city: str | None
    category: str | None
    maps_url: str | None
    place_id: str | None


@dataclass(frozen=True)
class ApifyResult:
    """One finished run: its ID and status, its cost in USD, and the places it found."""

    run_id: str
    status: str
    cost_usd: float
    places: list[ApifyPlace] = field(default_factory=list)


def to_place(item: dict) -> ApifyPlace | None:
    """Map one raw Google Maps item to an ApifyPlace. Items without a name are skipped."""
    name = (item.get("title") or "").strip()
    if not name:
        return None
    return ApifyPlace(
        name=name,
        website=item.get("website"),
        phone=item.get("phone"),
        address=item.get("address"),
        city=item.get("city"),
        category=item.get("categoryName"),
        maps_url=item.get("url"),
        place_id=item.get("placeId"),
    )


def run_apify(
    config: ApifyRunConfig,
    client,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ApifyResult:
    """Start one Google Maps run, wait for it, stop it if it overruns, and return its places."""
    run = client.actor(ACTOR).start(run_input=config.run_input(), **config.start_options())
    run_id = run["id"]
    resource = client.run(run_id)

    # Wait for the run to finish, up to our own deadline.
    deadline = clock() + config.timeout_secs + DEADLINE_MARGIN_SECONDS
    while run["status"] not in FINISHED and clock() < deadline:
        sleep(POLL_SECONDS)
        run = resource.get() or run

    # Still running at the deadline: stop it, so it can't keep spending.
    if run["status"] not in FINISHED:
        run = resource.abort() or run

    if run["status"] == "FAILED":
        raise ApifyRunError(f"Apify run {run_id} failed. Check the run in the Apify console.")

    # Read what it found. An aborted or timed-out run still keeps the places it collected.
    page = client.dataset(run["defaultDatasetId"]).list_items(limit=config.max_places)
    places = [place for item in page.items if (place := to_place(item))]
    return ApifyResult(
        run_id=run_id,
        status=run["status"],
        cost_usd=float(run.get("usageTotalUsd") or 0),
        places=places,
    )
