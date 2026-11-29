"""The dedupe step: one row per business, whichever sources found it.

Two leads are the same business when their email is identical, or their phone is identical
(compared as digits, so "(303) 555-0101" and "303.555.0101" match). Matches chain: if A shares a
phone with B and B shares an email with C, all three become one row.

A merged row keeps the first non-empty value of each field, in source order (Google Maps first,
since it has the best phone and address), and its source becomes e.g. "apify+exa".
"""

from .schema import SOURCES, Lead


def phone_key(phone: str | None) -> str | None:
    digits = "".join(c for c in phone or "" if c.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def email_key(email: str | None) -> str | None:
    email = (email or "").strip().lower()
    return email or None


def dedupe(leads: list[Lead]) -> tuple[list[Lead], int]:
    """Return (unique leads, how many duplicates were merged away)."""
    order = {s: i for i, s in enumerate(SOURCES)}
    leads = sorted(leads, key=lambda l: order.get(l.source, len(order)))  # stable: keeps each source's order

    # Union-find over lead indexes, joined by shared email or phone.
    parent = list(range(len(leads)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[str, int] = {}
    for i, lead in enumerate(leads):
        for key in (f"email:{k}" if (k := email_key(lead.email)) else None,
                    f"phone:{k}" if (k := phone_key(lead.phone)) else None):
            if key is None:
                continue
            if key in seen:
                parent[find(i)] = find(seen[key])
            else:
                seen[key] = i

    groups: dict[int, list[Lead]] = {}
    for i, lead in enumerate(leads):
        groups.setdefault(find(i), []).append(lead)
    merged = [merge(group) for _, group in sorted(groups.items())]
    return merged, len(leads) - len(merged)


def merge(group: list[Lead]) -> Lead:
    if len(group) == 1:
        return group[0]

    def first(attr: str):
        return next((getattr(l, attr) for l in group if getattr(l, attr)), None)

    return Lead(
        source="+".join(dict.fromkeys(l.source for l in group)),
        name=group[0].name,
        website=first("website"),
        phone=first("phone"),
        email=first("email"),
        address=first("address"),
        city=first("city"),
        category=first("category"),
        source_url=first("source_url"),
    )
