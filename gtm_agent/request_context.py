"""Per-run context: which Slack thread the run answers, and which rep it acts for.

slack_events.handle_message sets both before running the agent; the leadgen tool reads them so
the graph knows where to post and whose work it is. Context variables are per run, so two Slack
messages handled at the same time never see each other's values.
"""

from contextvars import ContextVar

# (channel, thread_ts), or None outside a Slack run.
slack_thread: ContextVar[tuple[str, str] | None] = ContextVar("slack_thread", default=None)

# The rep this run acts for: "admin" (default), "repA" or "repB". Set from the first word of the
# admin's message ("@gtm-agent repA find dentists…"); see slack_events.split_persona.
persona: ContextVar[str] = ContextVar("persona", default="admin")

# The runs row recording this request (db/repo.py), or None without a database.
run_id: ContextVar[int | None] = ContextVar("run_id", default=None)

# What the agent run cost, filled in by slack_events.run_agent from the SDK's final message.
run_usage: ContextVar[dict | None] = ContextVar("run_usage", default=None)

# Set by handle_message to a fresh dict per run. A tool that posts the run's whole reply itself (the
# style card) sets reply["posted"] = True, and the agent's own closing text is then not posted.
# A dict, not a bool: tools run in child tasks, and only a shared object carries the change back.
reply: ContextVar[dict | None] = ContextVar("reply", default=None)

# The Slack user who typed the message (for admin-only tools such as the scorecard).
actor: ContextVar[str | None] = ContextVar("actor", default=None)
