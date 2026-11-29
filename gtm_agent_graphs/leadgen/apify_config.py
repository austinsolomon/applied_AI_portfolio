"""Step 1 of the leadgen graph: configure the Apify Google Maps run.

Turns the two answers the agent collects in Slack (what kind of business, and where) into the
exact settings for one run of Apify's Google Maps scraper. Nothing here calls Apify; step 2 starts
the run with these settings.

The actor and its input fields are the ones the shipped pipeline uses
(past_builds/leadgen_pipeline_agents/src/leadgen/sourcing_maps.py).
"""

from dataclasses import dataclass

# Apify's Google Maps scraper.
ACTOR = "compass/crawler-google-places"

# Defaults for a first, small run: 10 places, at most $0.50, at most 3 minutes.
DEFAULT_MAX_PLACES = 10
DEFAULT_MAX_CHARGE_USD = 0.50
DEFAULT_TIMEOUT_SECS = 180

# Upper limits, so a typo can't start a huge or expensive run.
MAX_PLACES_LIMIT = 50
MAX_CHARGE_LIMIT_USD = 5.00


@dataclass(frozen=True)
class ApifyRunConfig:
    """Everything needed to start one Google Maps run."""

    keyword: str  # what to search for on Google Maps, e.g. "CFP financial planner"
    location: str  # where, e.g. "Denver, CO"
    max_places: int = DEFAULT_MAX_PLACES
    max_charge_usd: float = DEFAULT_MAX_CHARGE_USD
    timeout_secs: int = DEFAULT_TIMEOUT_SECS

    def run_input(self) -> dict:
        """The actor's input: what to search, where, and how many places to collect."""
        return {
            "searchStringsArray": [self.keyword],
            "locationQuery": self.location,
            "maxCrawledPlacesPerSearch": self.max_places,
            "language": "en",
        }

    def start_options(self) -> dict:
        """Apify's own safety caps for the run: spend, number of results, and run time.

        Apify stops the run when any cap is reached, so these hold even if our code crashes.
        """
        return {
            "max_total_charge_usd": self.max_charge_usd,
            "max_items": self.max_places,
            "timeout_secs": self.timeout_secs,
        }


def configure_apify(
    keyword: str,
    location: str,
    max_places: int = DEFAULT_MAX_PLACES,
    max_charge_usd: float = DEFAULT_MAX_CHARGE_USD,
    timeout_secs: int = DEFAULT_TIMEOUT_SECS,
) -> ApifyRunConfig:
    """Check the inputs and build the run settings. Raises ValueError on bad input."""
    keyword = keyword.strip()
    location = location.strip()
    if not keyword:
        raise ValueError("keyword is empty: say what kind of business to search for")
    if not location:
        raise ValueError("location is empty: say which city or area to search")
    if not 1 <= max_places <= MAX_PLACES_LIMIT:
        raise ValueError(f"max_places must be between 1 and {MAX_PLACES_LIMIT}, got {max_places}")
    if not 0 < max_charge_usd <= MAX_CHARGE_LIMIT_USD:
        raise ValueError(f"max_charge_usd must be above 0 and at most {MAX_CHARGE_LIMIT_USD}, got {max_charge_usd}")
    if timeout_secs <= 0:
        raise ValueError(f"timeout_secs must be positive, got {timeout_secs}")
    return ApifyRunConfig(keyword, location, max_places, max_charge_usd, timeout_secs)
