"""Settings that live in code instead of database tables (DESIGN.md section 8.2).

REPS: who the agent works for. Until repA and repB are real people, the admin acts as them by
starting a message with their name ("@gtm-agent repA …"); their Slack IDs stay empty until then.

BASELINE_MINUTES: how long a person would take by hand, per job. Each run copies the value into
runs.baseline_minutes when it's recorded, so changing it here never rewrites history.

STYLE_MODEL: the model that writes style notes (style.py); the agent's MODEL, so one setting
changes both.
"""

import os

REPS = {
    "admin": {"role": "admin", "slack_user_id": None},
    "repA": {"role": "rep", "slack_user_id": None},
    "repB": {"role": "rep", "slack_user_id": None},
}

BASELINE_MINUTES = {
    "leadgen": 5,   # sourcing one lead by hand
    "outreach": 5,  # writing one email by hand
}

STYLE_MODEL = os.environ.get("MODEL", "claude-sonnet-5-5")
