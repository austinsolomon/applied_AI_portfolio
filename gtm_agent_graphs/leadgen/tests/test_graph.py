import asyncio

from leadgen.apify_run import ApifyPlace, ApifyResult, ApifyRunError
from leadgen.graph import leadgen_graph
import leadgen.graph as graph_module


def place(n):
    return ApifyPlace(f"Dental {n}", f"https://dental{n}.com", f"(303) 555-01{n:02d}", f"{n} Pearl St",
                      "Boulder", "Dentist", f"https://maps.google.com/?cid={n}", f"p{n}")


class Recorder:
    def __init__(self):
        self.posts = []

    async def post(self, channel, thread_ts, text, blocks=None):
        self.posts.append((channel, thread_ts, text, blocks))


def run(state, monkeypatch, result=None, error=None):
    calls = []

    def fake_run_apify(config, client):
        calls.append(config)
        if error:
            raise error
        return result

    monkeypatch.setattr(graph_module, "run_apify", fake_run_apify)
    recorder = Recorder()
    base = {"channel": "C1", "thread_ts": "111.1"}
    asyncio.run(leadgen_graph.ainvoke({**base, **state},
                                      {"configurable": {"apify_client": lambda: object(), "post": recorder.post}}))
    return calls, recorder.posts


def test_default_request_runs_apify_and_posts_tagged_leads(monkeypatch):
    result = ApifyResult("run1", "SUCCEEDED", 0.04, [place(1), place(2)])
    calls, posts = run({"keyword": "dentists", "location": "Boulder, CO"}, monkeypatch, result)

    assert calls[0].run_input()["searchStringsArray"] == ["dentists"]
    assert calls[0].max_places == 10
    [(channel, thread_ts, text, blocks)] = posts
    assert (channel, thread_ts) == ("C1", "111.1")
    assert text.splitlines() == [
        '2 leads for "dentists" in Boulder, CO · 2 apify · $0.04',
        "1. Dental 1 · dental1.com · (303) 555-0101 · 1 Pearl St · apify",
        "2. Dental 2 · dental2.com · (303) 555-0102 · 2 Pearl St · apify",
    ]
    table = next(b for b in blocks if b["type"] == "table")
    assert [c["text"] for c in table["rows"][0]] == ["#", "Business", "Website", "Phone", "Address", "Source"]
    assert len(table["rows"]) == 3


def test_count_is_passed_to_apify(monkeypatch):
    calls, _ = run({"keyword": "dentists", "location": "Boulder, CO", "count": 5}, monkeypatch,
                   ApifyResult("run1", "SUCCEEDED", 0.02, []))
    assert calls[0].max_places == 5


def test_unknown_source_is_reported_and_skipped(monkeypatch):
    calls, posts = run({"keyword": "dentists", "location": "Boulder, CO", "sources": ["exa"]}, monkeypatch)
    assert calls == []
    assert posts[0][2].splitlines() == [
        '0 leads for "dentists" in Boulder, CO · $0.00', "No leads found.", "⚠️ exa isn't available yet"]
    assert not any(b["type"] == "table" for b in posts[0][3])


def test_bad_input_skips_apify_and_explains(monkeypatch):
    calls, posts = run({"keyword": "dentists", "location": " "}, monkeypatch)
    assert calls == []
    assert "⚠️ Google Maps: location is empty" in posts[0][2]


def test_failed_apify_run_is_reported(monkeypatch):
    calls, posts = run({"keyword": "dentists", "location": "Boulder, CO"}, monkeypatch,
                       error=ApifyRunError("Apify run run1 failed."))
    assert "⚠️ Google Maps: Apify run run1 failed." in posts[0][2]
