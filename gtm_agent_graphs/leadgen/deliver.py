"""The deliver step's message: a summary line plus a Slack table of the leads, tagged by source.

Slack's table block shows the leads as a real table inside the message, readable at a glance with
no download. Website cells are short links (the domain), and link previews are switched off when
posting, so nothing trails after the table.

    10 leads for "photographers" in New York, NY · 10 apify · $0.04
    ┌───┬──────────────┬──────────────┬──────────────┬─────────┬────────┐
    │ # │ Business     │ Website      │ Email / Phone│ Address │ Source │
    ├───┼──────────────┼──────────────┼──────────────┼─────────┼────────┤
    │ 1 │ Illusion …   │ illusion…com │ (718) 991-…  │ 1641 …  │ apify  │
    └───┴──────────────┴──────────────┴──────────────┴─────────┴────────┘
    ⚠️ problems, if any

`text` is always sent too: Slack shows it in notifications, and the poster falls back to it if
Slack ever rejects the table.
"""

import json
from urllib.parse import urlparse

from .schema import Lead

# Slack's table block allows 100 rows (including the header row) and 20 columns.
MAX_ROWS = 99
# Stay well under Slack's 40,000-character message limit for the plain-text version.
MAX_CHARS = 3_500

HEADERS = ["#", "Business", "Website", "Email", "Phone", "Address", "Source"]


def summary_line(keyword: str, location: str, leads: list[Lead], costs: list[tuple[str, float]], merged: int = 0,
                 persona: str = "admin") -> str:
    total = sum(cost for _, cost in costs)
    by_source = " · ".join(f"{sum(1 for l in leads if l.source == s)} {s}" for s in dict.fromkeys(l.source for l in leads))
    dupes = f" · {merged} duplicate{'s' if merged != 1 else ''} merged" if merged else ""
    for_whom = "" if persona == "admin" else f" · for {persona}"
    return (f'{len(leads)} leads for "{keyword}" in {location}' + (f" · {by_source}" if leads else "") + dupes
            + f" · ${total:.2f}" + for_whom)


def domain(url: str) -> str:
    """https://www.example.com/path?x=1 → example.com"""
    host = urlparse(url if "://" in url else f"https://{url}").netloc
    return host.removeprefix("www.") or url


def text_cell(value: str | int | None) -> dict:
    return {"type": "raw_text", "text": str(value) if value not in (None, "") else "—"}


def link_cell(url: str | None) -> dict:
    if not url:
        return text_cell(None)
    return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
        {"type": "link", "url": url, "text": domain(url)}]}]}


def leads_table(leads: list[Lead]) -> dict:
    rows = [[text_cell(h) for h in HEADERS]]
    for n, lead in enumerate(leads[:MAX_ROWS], 1):
        rows.append([text_cell(n), text_cell(lead.name), link_cell(lead.website), text_cell(lead.email),
                     text_cell(lead.phone), text_cell(lead.address), text_cell(lead.source)])
    # Wrap the long columns (Business, Address); right-align the row number.
    return {"type": "table", "rows": rows,
            "column_settings": [{"align": "right"}, {"is_wrapped": True}, {"align": "left"}, {"align": "left"},
                                {"align": "left"}, {"is_wrapped": True}, {"align": "left"}]}


def outreach_button(run_id: int | None, leads: list[Lead]) -> dict | None:
    """[Draft outreach] under the table, only when the run was saved and some lead has an email."""
    with_email = sum(1 for lead in leads if lead.email)
    if run_id is None or not with_email:
        return None
    return {"type": "actions", "elements": [{
        "type": "button", "action_id": "outreach_start", "style": "primary", "value": json.dumps({"run_id": run_id}),
        "text": {"type": "plain_text", "text": f"Draft outreach ({with_email} with email)"}}]}


def format_leads(keyword: str, location: str, leads: list[Lead], costs: list[tuple[str, float]],
                 errors: list[str], merged: int = 0, persona: str = "admin",
                 run_id: int | None = None) -> tuple[str, list[dict]]:
    """The message as (text, blocks): a summary, the leads table, any problems, [Draft outreach]."""
    summary = summary_line(keyword, location, leads, costs, merged, persona)
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{summary}*"}}]
    if leads:
        blocks.append(leads_table(leads))
        if len(leads) > MAX_ROWS:
            errors = [*errors, f"showing the first {MAX_ROWS} of {len(leads)} leads"]
    else:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "No leads found."}})
    if errors:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "\n".join(f"⚠️ {e}" for e in errors)}]})
    if (button := outreach_button(run_id, leads)) is not None:
        blocks.append(button)
    return plain_text(summary, leads, errors), blocks


def plain_text(summary: str, leads: list[Lead], errors: list[str]) -> str:
    """The same content as numbered lines: for notifications, and the fallback if blocks fail."""
    lines = [summary]
    for n, lead in enumerate(leads, 1):
        details = " · ".join(part for part in (lead.website and domain(lead.website), lead.email, lead.phone, lead.address) if part)
        lines.append(f"{n}. {lead.name}" + (f" · {details}" if details else "") + f" · {lead.source}")
    if not leads:
        lines.append("No leads found.")
    lines += [f"⚠️ {error}" for error in errors]
    text = "\n".join(lines)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n…(list cut short)"
