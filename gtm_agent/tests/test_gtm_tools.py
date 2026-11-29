import asyncio

import gtm_tools
from gtm_tools import create_google_maps_tool
from leadgen.apify_run import ApifyPlace, ApifyResult, ApifyRunError


def call(tool, args):
    result = asyncio.run(tool.handler(args))
    return result["content"][0]["text"]


def fake_run(places, status="SUCCEEDED"):
    def run_apify(config, client):
        fake_run.config = config
        return ApifyResult(run_id="run1", status=status, cost_usd=0.04, places=places)

    return run_apify


def test_returns_numbered_places_with_cost(monkeypatch):
    places = [
        ApifyPlace("Summit Wealth", "https://summitwealth.com", "(303) 555-0101", "1 Main St", "Denver",
                   "Financial planner", None, "p1"),
        ApifyPlace("Peak Planning", None, None, None, "Denver", None, None, "p2"),
    ]
    monkeypatch.setattr(gtm_tools, "run_apify", fake_run(places))
    text = call(create_google_maps_tool(make_client=lambda: object()),
                {"keyword": " CFP financial planner ", "location": "Denver, CO"})

    assert fake_run.config.run_input()["searchStringsArray"] == ["CFP financial planner"]
    assert text.splitlines() == [
        'Google Maps: 2 places for "CFP financial planner" in Denver, CO ($0.04, run SUCCEEDED).',
        "1. Summit Wealth · https://summitwealth.com · (303) 555-0101 · 1 Main St",
        "2. Peak Planning",
    ]


def test_missing_location_is_reported_not_run(monkeypatch):
    monkeypatch.setattr(gtm_tools, "run_apify", fake_run([]))
    text = call(create_google_maps_tool(make_client=lambda: object()), {"keyword": "dentists", "location": " "})
    assert text == "Google Maps search didn't run: location is empty: say which city or area to search"


def test_missing_token_is_reported(monkeypatch):
    monkeypatch.delenv("APIFY_API_KEY", raising=False)
    text = call(create_google_maps_tool(), {"keyword": "dentists", "location": "Boulder, CO"})
    assert text == "Google Maps search didn't run: APIFY_API_KEY is not set, so Apify can't be called."


def test_failed_run_is_reported(monkeypatch):
    def failing(config, client):
        raise ApifyRunError("Apify run run1 failed. Check the run in the Apify console.")

    monkeypatch.setattr(gtm_tools, "run_apify", failing)
    text = call(create_google_maps_tool(make_client=lambda: object()), {"keyword": "dentists", "location": "Boulder, CO"})
    assert "run1 failed" in text
