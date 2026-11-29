"""The deliver step's text: the leads as numbered lines, tagged by source, plus cost and problems."""

from .schema import Lead

# Stay well under Slack's 40,000-character message limit.
MAX_CHARS = 3_500


def format_leads(keyword: str, location: str, leads: list[Lead], costs: list[tuple[str, float]],
                 errors: list[str]) -> str:
    total = sum(cost for _, cost in costs)
    by_source = " · ".join(f"{sum(1 for l in leads if l.source == s)} {s}" for s in dict.fromkeys(l.source for l in leads))
    lines = [f'{len(leads)} leads for "{keyword}" in {location}' + (f" ({by_source})" if leads else "") + f" · ${total:.2f}"]
    for n, lead in enumerate(leads, 1):
        details = " · ".join(part for part in (lead.website, lead.phone, lead.address) if part)
        lines.append(f"{n}. {lead.name}" + (f" · {details}" if details else "") + f" · {lead.source}")
    if not leads:
        lines.append("No leads found.")
    lines += [f"⚠️ {error}" for error in errors]
    text = "\n".join(lines)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n…(list cut short)"
