"""Write one outreach email: style notes + locked rules + lead + homepage text → detail, subject, body.

One Claude call per lead (structured output). The call itself comes in from the caller (`write`),
so the graph has no SDK dependency and tests pass a fake.
"""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, Field


class EmailDraft(BaseModel):
    detail: str = Field(description="The one specific detail from their homepage the email uses, in under 12 "
                                    "words; empty if the homepage gave nothing usable")
    subject: str = Field(description="Subject line, under 8 words")
    body: str = Field(description="The email body, greeting to sign-off, plain text")


SYSTEM = """You write first-touch cold emails for a sales rep, in the rep's own style.

Follow the rep's style notes closely, and the locked rules exactly; locked rules win over everything.
Personalize with exactly one specific, true detail from the lead's homepage text. Never invent facts
about the lead: if the homepage text is empty or unhelpful, write a short honest email without a
detail and leave `detail` empty. Plain text, no markdown, no placeholders like [Name]."""

Write = Callable[[str, str, type[BaseModel]], Awaitable[tuple[BaseModel, float]]]


def draft_prompt(lead: dict, notes: str, locked_rules: str, homepage: str) -> str:
    return (f"Style notes:\n{notes}\n\nLocked rules:\n{locked_rules or '(none)'}\n\n"
            f"Lead: {lead['name']}\nWebsite: {lead.get('website') or '(none)'}\nEmail: {lead.get('email')}\n\n"
            f"Homepage text:\n{homepage or '(not available)'}")


async def write_draft(lead: dict, notes: str, locked_rules: str, homepage: str, write: Write) -> tuple[EmailDraft, float]:
    return await write(SYSTEM, draft_prompt(lead, notes, locked_rules, homepage), EmailDraft)
