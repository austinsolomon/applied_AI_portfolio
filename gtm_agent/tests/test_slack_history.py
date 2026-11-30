import asyncio

import slack_history
from slack_history import format_history, thread_prompt, with_history

THREAD = [
    {"ts": "100.0", "user": "U1", "text": "<@U0BOT> great i want leads for massage therapists in seattle washington"},
    {"ts": "101.0", "bot_id": "B1", "text": "I'm on it...running"},
    {"ts": "102.0", "bot_id": "B1", "text": "Started a leadgen run: apify, exa for \"massage therapists\" in Seattle, WA."},
    {"ts": "103.0", "bot_id": "B1", "text": "19 leads for \"massage therapists\" in Seattle, WA · 9 apify · 9 exa · $0.01"},
    {"ts": "104.0", "user": "U1", "text": "<@U0BOT> only exa, add another 5"},
]


def test_history_is_labeled_oldest_first_and_skips_acks_and_the_current_message():
    assert format_history(THREAD, current_ts="104.0").splitlines() == [
        "user: great i want leads for massage therapists in seattle washington",
        'bot: Started a leadgen run: apify, exa for "massage therapists" in Seattle, WA.',
        'bot: 19 leads for "massage therapists" in Seattle, WA · 9 apify · 9 exa · $0.01',
    ]


def test_old_and_new_acks_are_skipped():
    messages = [{"ts": "1.0", "bot_id": "B", "text": "I'm on it...running (as repA)"},
                {"ts": "2.0", "bot_id": "B", "text": "I'm on it..."},
                {"ts": "3.0", "bot_id": "B", "text": "I'm on it... (as repB)"}]
    assert format_history(messages, current_ts="9.0") == ""


def test_history_is_capped_by_message_count_and_characters(monkeypatch):
    many = [{"ts": f"{n}.0", "user": "U1", "text": f"message {n}"} for n in range(1, 60)]
    assert len(format_history(many, current_ts="100.0").splitlines()) == slack_history.MAX_MESSAGES
    monkeypatch.setattr(slack_history, "MAX_CHARS", 50)
    lines = format_history(many, current_ts="100.0").splitlines()
    assert lines[-1] == "user: message 59" and sum(len(l) + 1 for l in lines) <= 50


def test_prompt_puts_history_before_the_new_message():
    prompt = with_history("user: dentists in Denver", "only exa")
    assert prompt.startswith("Conversation so far in this Slack thread")
    assert prompt.endswith("user: dentists in Denver\n\nNew message: only exa")
    assert with_history("", "only exa") == "only exa"


def test_thread_prompt_fetches_the_thread():
    async def fake_fetch(channel, thread_ts):
        assert (channel, thread_ts) == ("C1", "100.0")
        return THREAD

    prompt = asyncio.run(thread_prompt("only exa, add another 5", "C1", "100.0", "104.0", fetch=fake_fetch))
    assert "Seattle, WA" in prompt and prompt.endswith("New message: only exa, add another 5")


def test_slack_failure_runs_without_history():
    async def failing(channel, thread_ts):
        raise RuntimeError("conversations.replies failed: missing_scope")

    assert asyncio.run(thread_prompt("only exa", "C1", "100.0", "104.0", fetch=failing)) == "only exa"
