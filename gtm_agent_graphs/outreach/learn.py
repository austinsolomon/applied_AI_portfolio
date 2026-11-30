"""Learn from one edited draft: current notes + the first draft + the rep's final text → new notes.

DESIGN.md 5.2. One Claude call per edited draft (structured output). Locked rules are passed in for
reference and kept verbatim by the caller; the notes learn style, never facts about that lead.
"""

from pydantic import BaseModel, Field

from .draft import Write


class Learned(BaseModel):
    notes: str = Field(description="The full updated style notes, same sections and format as before")
    reason: str = Field(description="What changed and why, in under 10 words; 'no style change' if none")
    changed: bool = Field(description="False when the edit was only about facts of this lead, not style")


SYSTEM = """You keep a sales rep's email style notes up to date by learning from their edits.

You get the current notes, the rep's locked rules, the email the assistant drafted, and the version
the rep actually sent. Work out what the edit says about how the rep likes to write (tone, length,
structure, opening, ask, sign-off) and update the notes with small, specific changes.

Rules:
- Learn style, not facts: never copy names, places, services or other details of this lead.
- Keep the same sections and format; change only what the edit shows. Prefer small changes.
- Don't reverse something the notes already say unless the edit clearly reverses it.
- Locked rules are fixed and kept separately: don't repeat them, never contradict them.
- If the edit only fixed facts about this lead, return the notes unchanged with changed = false."""


def learn_prompt(notes: str, locked_rules: str, subject: str, first_body: str, final_subject: str,
                 final_body: str) -> str:
    return (f"Current notes:\n{notes}\n\nLocked rules:\n{locked_rules or '(none)'}\n\n"
            f"Drafted:\nSubject: {subject}\n{first_body}\n\nThe rep's version:\nSubject: {final_subject}\n{final_body}")


async def learn_from_edit(notes: str, locked_rules: str, draft: dict, final_subject: str, final_body: str,
                          write: Write) -> tuple[Learned, float]:
    return await write(SYSTEM, learn_prompt(notes, locked_rules, draft["subject"], draft["first_body"],
                                            final_subject, final_body), Learned)
