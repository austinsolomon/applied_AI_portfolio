"""Which Slack thread the current agent run is answering.

slack_events.handle_message sets it before running the agent; the leadgen tool reads it so the
graph knows where to post its results. A context variable is per run, so two Slack messages
handled at the same time never see each other's thread.
"""

from contextvars import ContextVar

# (channel, thread_ts), or None outside a Slack run.
slack_thread: ContextVar[tuple[str, str] | None] = ContextVar("slack_thread", default=None)
