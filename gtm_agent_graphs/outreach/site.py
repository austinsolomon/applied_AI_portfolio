"""Read a lead's homepage as plain text, for one specific detail in the email.

    https://dreamscape.com → GET (5 s, redirects followed) → scripts/styles/tags removed
                           → whitespace collapsed → first ≈4,000 characters

Anything that goes wrong (timeout, 404, not HTML, a private address) returns "" and the draft is
written without a homepage detail; it never stops the batch.
"""

import html
import ipaddress
import re
from urllib.parse import urlparse

import httpx

MAX_CHARS = 4_000
TIMEOUT_SECONDS = 5

DROP = re.compile(r"<(script|style|noscript|svg|head)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
TAG = re.compile(r"<[^>]+>")
SPACE = re.compile(r"\s+")


def page_text(raw_html: str) -> str:
    text = TAG.sub(" ", DROP.sub(" ", raw_html))
    return SPACE.sub(" ", html.unescape(text)).strip()[:MAX_CHARS]


def public_url(url: str | None) -> str | None:
    """http(s) URLs to public hosts only: no localhost, no IP addresses (e.g. cloud metadata)."""
    if not url:
        return None
    url = url if "://" in url else f"https://{url}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host or host == "localhost" or host.endswith(".internal"):
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        return url


async def fetch_homepage(url: str | None) -> str:
    url = public_url(url)
    if url is None:
        return ""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; outreach-draft/1.0)"}) as client:
            response = await client.get(url)
        if response.status_code >= 400 or "html" not in response.headers.get("content-type", ""):
            return ""
        return page_text(response.text)
    except Exception:  # a slow or broken site never stops the batch
        return ""
