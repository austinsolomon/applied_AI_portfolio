"""The one shape every lead takes, whichever source found it.

Each source (Apify Google Maps today, Exa next) maps its own results into Lead, with `source`
saying where it came from, so later steps (merge, dedupe, Salesforce) handle one format.
"""

from dataclasses import dataclass

# The sources the graph knows how to run. A request may name any subset.
SOURCES = ("apify", "exa")
DEFAULT_SOURCES = ["apify", "exa"]


@dataclass(frozen=True)
class Lead:
    source: str  # "apify" (Google Maps) or, later, "exa"
    name: str
    website: str | None = None
    phone: str | None = None
    address: str | None = None
    city: str | None = None
    category: str | None = None
    source_url: str | None = None  # the Google Maps link or the Exa result URL
    email: str | None = None  # from the page text (Exa); dedupe matches on it
