import asyncio

import gtm_tools
from gtm_tools import create_leadgen_tool
from request_context import slack_thread


def test_leadgen_starts_the_graph_in_the_background_and_returns_at_once(monkeypatch):
    started = []

    async def fake_run_leadgen(state, apify_client, post, exa_post):
        started.append(state)

    monkeypatch.setattr(gtm_tools, "run_leadgen", fake_run_leadgen)
    tool = create_leadgen_tool(apify_client=lambda: object(), post=lambda *a: None)

    async def scenario():
        slack_thread.set(("C1", "111.1"))
        result = await tool.handler({"keyword": " dentists ", "location": "Boulder, CO"})
        await asyncio.sleep(0)  # let the background task start
        return result["content"][0]["text"]

    text = asyncio.run(scenario())
    assert text == ('Started a leadgen run: apify, exa for "dentists" in Boulder, CO, 10 per source. '
                    "The results will be posted in this thread (usually 1-2 minutes).")
    assert started == [{"keyword": "dentists", "location": "Boulder, CO", "sources": ["apify", "exa"], "count": 10,
                        "channel": "C1", "thread_ts": "111.1", "persona": "admin", "run_id": None}]


def test_leadgen_passes_sources_and_count(monkeypatch):
    started = []

    async def fake_run_leadgen(state, apify_client, post, exa_post):
        started.append(state)

    monkeypatch.setattr(gtm_tools, "run_leadgen", fake_run_leadgen)
    tool = create_leadgen_tool(apify_client=lambda: object(), post=lambda *a: None)

    async def scenario():
        slack_thread.set(("C1", "111.1"))
        await tool.handler({"keyword": "CFP", "location": "Denver, CO", "sources": ["apify"], "count": 20})
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert (started[0]["sources"], started[0]["count"]) == (["apify"], 20)


def test_leadgen_outside_slack_refuses():
    tool = create_leadgen_tool(apify_client=lambda: object(), post=lambda *a: None)
    text = asyncio.run(tool.handler({"keyword": "dentists", "location": "Boulder, CO"}))["content"][0]["text"]
    assert text.startswith("Leadgen can only run from Slack")


def test_a_crashing_graph_is_reported_in_the_thread(monkeypatch):
    posts = []

    async def post(channel, thread_ts, text):
        posts.append((channel, thread_ts, text))

    class Boom:
        async def ainvoke(self, state, config):
            raise RuntimeError("boom")

    monkeypatch.setattr(gtm_tools, "leadgen_graph", Boom())
    asyncio.run(gtm_tools.run_leadgen({"channel": "C1", "thread_ts": "111.1"}, lambda: object(), post))
    assert posts == [("C1", "111.1", "Sorry, the leadgen run failed: boom")]


def test_missing_apify_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("APIFY_API_KEY", raising=False)
    try:
        gtm_tools.default_apify_client()
    except gtm_tools.ApifyRunError as error:
        assert str(error) == "APIFY_API_KEY is not set, so Apify can't be called."
    else:
        raise AssertionError("expected ApifyRunError")


def test_missing_exa_key_is_a_clear_error(monkeypatch):
    from leadgen.exa_source import ExaRunError

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    try:
        gtm_tools.default_exa_post("https://api.exa.ai/search", {})
    except ExaRunError as error:
        assert str(error) == "EXA_API_KEY is not set, so Exa can't be called."
    else:
        raise AssertionError("expected ExaRunError")


def test_leadgen_records_who_the_run_is_for(monkeypatch):
    from request_context import persona

    started = []

    async def fake_run_leadgen(state, apify_client, post, exa_post):
        started.append(state)

    monkeypatch.setattr(gtm_tools, "run_leadgen", fake_run_leadgen)
    tool = create_leadgen_tool(apify_client=lambda: object(), post=lambda *a: None)

    async def scenario():
        slack_thread.set(("C1", "111.1"))
        persona.set("repA")
        result = await tool.handler({"keyword": "dentists", "location": "Denver, CO"})
        await asyncio.sleep(0)
        return result["content"][0]["text"]

    text = asyncio.run(scenario())
    assert started[0]["persona"] == "repA"
    assert text.startswith('Started a leadgen run for repA: apify, exa for "dentists" in Denver, CO')
