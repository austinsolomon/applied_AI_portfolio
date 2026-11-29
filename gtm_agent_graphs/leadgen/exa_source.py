"""Exa as a lead source: configure the search, run it, and map results to Leads tagged exa.

    exa_configure  ExaSearchConfig: query "<keyword> in <location>", company pages only,
                   directories excluded, N results
    exa_run        one call to Exa's search API (with page text); each result becomes a Lead.
                   Email and phone are read from the page text, so dedupe can match them.

Uses Exa's REST API directly (POST https://api.exa.ai/search) with an injected `post` function,
so tests pass a fake and never spend money. Same request shape as the shipped pipeline:
type "auto", category "company", page text in the same call.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .schema import Lead

EXA_URL = "https://api.exa.ai/search"
DEFAULT_RESULTS = 10
MAX_RESULTS = 50
PAGE_TEXT_CHARACTERS = 3000

# Directories and platforms: their pages list many businesses, so they aren't leads themselves.
EXCLUDED_DOMAINS = [
    "yelp.com", "linkedin.com", "facebook.com", "instagram.com", "yellowpages.com", "bbb.org",
    "mapquest.com", "angi.com", "thumbtack.com", "nextdoor.com", "tripadvisor.com", "zocdoc.com",
    "healthgrades.com", "wikipedia.org", "reddit.com", "youtube.com", "x.com", "twitter.com",
]

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?:\+?1[\s.-]?)?\(?\b(\d{3})\)?[\s.-]?(\d{3})[\s.-]?(\d{4})\b")
NOT_EMAIL_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")


class ExaRunError(Exception):
    """The search failed. Messages never contain the API key."""


@dataclass(frozen=True)
class ExaSearchConfig:
    query: str
    num_results: int = DEFAULT_RESULTS
    exclude_domains: list[str] = field(default_factory=lambda: list(EXCLUDED_DOMAINS))

    def request_body(self) -> dict:
        return {
            "query": self.query,
            "type": "auto",
            "category": "company",
            "numResults": self.num_results,
            "excludeDomains": self.exclude_domains,
            "contents": {"text": {"maxCharacters": PAGE_TEXT_CHARACTERS}},
        }


@dataclass(frozen=True)
class ExaResult:
    cost_usd: float
    leads: list[Lead]


def configure_exa(keyword: str, location: str, num_results: int = DEFAULT_RESULTS) -> ExaSearchConfig:
    """Check the inputs and build the search. Raises ValueError on bad input."""
    keyword, location = keyword.strip(), location.strip()
    if not keyword:
        raise ValueError("keyword is empty: say what kind of business to search for")
    if not location:
        raise ValueError("location is empty: say which city or area to search")
    if not 1 <= num_results <= MAX_RESULTS:
        raise ValueError(f"num_results must be between 1 and {MAX_RESULTS}, got {num_results}")
    return ExaSearchConfig(query=f"{keyword} in {location}", num_results=num_results)


def first_email(text: str) -> str | None:
    for match in EMAIL.finditer(text or ""):
        email = match.group(0).rstrip(".")
        if not email.lower().endswith(NOT_EMAIL_ENDINGS):
            return email
    return None


def first_phone(text: str) -> str | None:
    match = PHONE.search(text or "")
    return f"({match.group(1)}) {match.group(2)}-{match.group(3)}" if match else None


def business_name(title: str, url: str) -> str:
    """Page titles look like "Home - Illusion Photo NYC" or "Dentist | Smile Co"; keep the short part."""
    parts = [p.strip() for p in re.split(r"\s+[|–—-]\s+", title or "") if p.strip()]
    parts = [p for p in parts if p.lower() not in {"home", "homepage", "welcome"}] or parts
    name = min(parts, key=len) if parts else url
    return name[:80]


def to_lead(result: dict) -> Lead | None:
    url = result.get("url")
    if not url:
        return None
    text = result.get("text") or ""
    return Lead(
        source="exa",
        name=business_name(result.get("title") or "", url),
        website=url,
        phone=first_phone(text),
        email=first_email(text),
        source_url=url,
    )


def run_exa(config: ExaSearchConfig, post: Callable[[str, dict], dict]) -> ExaResult:
    """One Exa search. `post(url, body)` sends the request and returns the JSON response."""
    try:
        response = post(EXA_URL, config.request_body())
    except Exception as error:  # network or HTTP error from the poster
        raise ExaRunError(f"Exa search failed: {type(error).__name__}") from error
    if "results" not in response:
        raise ExaRunError(f"Exa search failed: {response.get('error', 'no results in the response')}")
    leads = [lead for result in response["results"] if (lead := to_lead(result))]
    cost = float((response.get("costDollars") or {}).get("total") or 0)
    return ExaResult(cost_usd=cost, leads=leads[: config.num_results])
