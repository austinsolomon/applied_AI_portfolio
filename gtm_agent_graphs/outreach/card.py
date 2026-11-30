"""The outreach card: one Slack message per batch, updated in place for every draft.

    Draft 3 of 9 · repA · style v5
    Lead 2 · edited ✓
    To: Dreamscape Massage · dreamscape.com · hi@dreamscape.com
    Detail: deep-tissue and sports massage focus
    Subject: …
    Body …
    [← Back] [Approve] [Edit] [Skip] [Approve all (7)]
    (Back hidden on draft 1; Approve all asks to confirm and is hidden on the last draft)

Button values carry the run and draft IDs, so a click on an old card is recognized and ignored.
"""

import json

DONE_MARK = {"approved": "approved ✓", "edited": "edited ✓", "skipped": "skipped"}


def _button(action_id: str, text: str, value: dict, primary: bool = False) -> dict:
    button = {"type": "button", "action_id": action_id, "text": {"type": "plain_text", "text": text},
              "value": json.dumps(value)}
    return {**button, "style": "primary"} if primary else button


def card_blocks(run_id: int, rep: str, draft: dict, lead: dict, number: int, total: int,
                previous: dict | None = None) -> tuple[str, list[dict]]:
    """(notification text, blocks) for one draft. `previous` is the draft before it, if decided."""
    header = f"Draft {number} of {total} · {rep} · style v{draft['style_version']}"
    if draft.get("decision"):
        header += f" · reopened (was {DONE_MARK[draft['decision']]})"
    context = [header]
    if previous and previous.get("decision"):
        context.append(f"Lead {number - 1} · {DONE_MARK[previous['decision']]}")
    website = lead.get("website")
    to = " · ".join(part for part in (f"*{lead['name']}*", website and f"<{website}|{website.split('//')[-1].strip('/')}>",
                                      lead.get("email")) if part)
    blocks = [
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "\n".join(context)}]},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"To: {to}"}},
    ]
    if draft.get("site_detail"):
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"Detail: {draft['site_detail']}"}]})
    blocks += [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Subject:* {draft['subject']}"}},
        {"type": "section", "text": {"type": "plain_text", "text": draft["first_body"][:2_900]}},
    ]
    value = {"run_id": run_id, "draft_id": draft["id"]}
    buttons = [] if number == 1 or draft.get("decision") else [_button("outreach_back", "← Back", value)]
    buttons += [_button("outreach_approve", "Approve", value, primary=True), _button("outreach_edit", "Edit", value),
                _button("outreach_skip", "Skip", value)]
    left = total - number
    if left > 0:
        rest = _button("outreach_approve_all", f"Approve all ({left + 1})", value)
        rest["confirm"] = {"title": {"type": "plain_text", "text": "Approve all?"},
                           "text": {"type": "plain_text", "text": f"Approve this draft and write and approve the "
                                    f"remaining {left} with the current style notes, without reviewing them."},
                           "confirm": {"type": "plain_text", "text": "Approve all"},
                           "deny": {"type": "plain_text", "text": "Cancel"}}
        buttons.append(rest)
    blocks.append({"type": "actions", "elements": buttons})
    return header, blocks


def working_blocks(blocks: list[dict], note: str) -> list[dict]:
    """The same card without buttons plus a status line, shown the moment a button is clicked."""
    kept = [b for b in blocks if b.get("type") != "actions"]
    return kept + [{"type": "context", "elements": [{"type": "mrkdwn", "text": note}]}]


def summary_text(rep: str, counts: dict, total: int, no_email: int, style_from: int, style_to: int,
                 learned: int, unreviewed: int = 0) -> str:
    parts = [f"{counts.get('approved', 0)} approved", f"{counts.get('edited', 0)} edited",
             f"{counts.get('skipped', 0)} skipped"]
    text = f"Done for {rep}: " + " · ".join(parts) + f" of {total} drafts"
    if unreviewed:
        text += f"\n{unreviewed} approved with Approve all, without review"
    if no_email:
        text += f"\n{no_email} lead{'s' if no_email != 1 else ''} had no email"
    if style_to != style_from:
        text += f"\nStyle notes: v{style_from} → v{style_to} ({learned} learned from your edits)"
    return text


def _cell(value) -> dict:
    return {"type": "raw_text", "text": str(value) if value not in (None, "") else "—"}


def summary_blocks(text: str, rep: str, counts: dict, total: int, no_email: int, style_from: int, style_to: int,
                   learned: int, unreviewed: int, drafts: list[dict]) -> tuple[list[dict], list[dict] | None]:
    """The finished batch as (card blocks, drafts blocks).

    Slack allows one table per message, so the card shows the totals as a one-row table and the
    per-draft table goes in a second message right below it:

        Done for repB · 5 drafts
        │ Approved │ Edited │ Skipped │ Without review │ No email │ Style notes │
        │    5     │   0    │    0    │       4        │    14    │ v1 (same)   │

        Drafts for repB
        │ # │ Business │ Email │ Subject │ Decision │ Style │
    """
    style = f"v{style_from} → v{style_to} ({learned} learned)" if style_to != style_from else f"v{style_to} (unchanged)"
    header = ["Approved", "Edited", "Skipped", "Approved without review", "Leads without email", "Style notes"]
    values = [counts.get("approved", 0), counts.get("edited", 0), counts.get("skipped", 0), unreviewed, no_email, style]
    card = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Done for {rep}* · {total} drafts"}},
        {"type": "table", "rows": [[_cell(h) for h in header], [_cell(v) for v in values]],
         "column_settings": [{"align": "right"}] * 5 + [{"align": "left"}]},
    ]
    if not drafts:
        return card, None
    rows = [[_cell(h) for h in ("#", "Business", "Email", "Subject", "Decision", "Style")]]
    for d in drafts[:99]:
        decision = d.get("decision") or "—"
        if decision == "approved" and d.get("shown_at") is None:
            decision = "approved (all)"
        subject = d.get("final_subject") or d.get("subject") or ""
        rows.append([_cell(d["position"] + 1), _cell(d.get("name")), _cell(d.get("email")),
                     _cell(subject[:60]), _cell(decision), _cell(f"v{d['style_version']}")])
    table = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*Drafts for {rep}*"}},
             {"type": "table", "rows": rows,
              "column_settings": [{"align": "right"}, {"is_wrapped": True}, {"align": "left"},
                                  {"is_wrapped": True}, {"align": "left"}, {"align": "left"}]}]
    return card, table
