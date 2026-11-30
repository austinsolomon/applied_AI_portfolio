import asyncio

import leadgen.graph as graph_module
from leadgen.apify_run import ApifyPlace, ApifyResult, ApifyRunError
from leadgen.graph import leadgen_graph


def place(n, phone=None):
    return ApifyPlace(f"Dental {n}", f"https://dental{n}.com", phone or f"(303) 555-01{n:02d}", f"{n} Pearl St",
                      "Boulder", "Dentist", f"https://maps.google.com/?cid={n}", f"p{n}")


def exa_response(*results, cost=0.007):
    return {"results": list(results), "costDollars": {"total": cost}}


def exa_page(url, title, text=""):
    return {"url": url, "title": title, "text": text}


class Recorder:
    def __init__(self):
        self.posts = []

    async def post(self, channel, thread_ts, text, blocks=None):
        self.posts.append((channel, thread_ts, text, blocks))


def run(state, monkeypatch, apify=None, apify_error=None, exa=None, exa_error=None):
    apify_calls, exa_calls = [], []

    def fake_run_apify(config, client):
        apify_calls.append(config)
        if apify_error:
            raise apify_error
        return apify or ApifyResult("run1", "SUCCEEDED", 0.0, [])

    def fake_exa_post(url, body):
        exa_calls.append(body)
        if exa_error:
            raise exa_error
        return exa or exa_response()

    monkeypatch.setattr(graph_module, "run_apify", fake_run_apify)
    recorder = Recorder()
    config = {"configurable": {"apify_client": lambda: object(), "exa_post": fake_exa_post, "post": recorder.post}}
    asyncio.run(leadgen_graph.ainvoke({"channel": "C1", "thread_ts": "111.1", **state}, config))
    return apify_calls, exa_calls, recorder.posts


def table_rows(blocks):
    table = next(b for b in blocks if b["type"] == "table")
    return [[c.get("text") or c["elements"][0]["elements"][0]["text"] for c in row] for row in table["rows"]]


def test_default_request_runs_both_sources_and_posts_one_table(monkeypatch):
    apify = ApifyResult("run1", "SUCCEEDED", 0.04, [place(1), place(2)])
    exa = exa_response(exa_page("https://smiles.com/", "Home - Smiles Dental", "Call (720) 555-0199 or hi@smiles.com"))
    apify_calls, exa_calls, posts = run({"keyword": "dentists", "location": "Boulder, CO"}, monkeypatch, apify, exa=exa)

    assert apify_calls[0].max_places == 10
    assert exa_calls[0]["query"] == "dentists in Boulder, CO"
    assert exa_calls[0]["category"] == "company" and exa_calls[0]["numResults"] == 10
    [(channel, thread_ts, text, blocks)] = posts  # one message, after both lanes
    assert (channel, thread_ts) == ("C1", "111.1")
    assert text.splitlines()[0] == '3 leads for "dentists" in Boulder, CO · 2 apify · 1 exa · $0.05'
    rows = table_rows(blocks)
    assert rows[0] == ["#", "Business", "Website", "Email", "Phone", "Address", "Source"]
    assert rows[3] == ["3", "Smiles Dental", "smiles.com", "hi@smiles.com", "(720) 555-0199", "—", "exa"]


def test_same_phone_from_both_sources_becomes_one_row(monkeypatch):
    apify = ApifyResult("run1", "SUCCEEDED", 0.04, [place(1, phone="(303) 555-0101")])
    exa = exa_response(exa_page("https://dental1.com/", "Dental One | Boulder dentist", "Book: 303.555.0101 · team@dental1.com"))
    _, _, posts = run({"keyword": "dentists", "location": "Boulder, CO"}, monkeypatch, apify, exa=exa)

    text, blocks = posts[0][2], posts[0][3]
    assert text.splitlines()[0] == '1 leads for "dentists" in Boulder, CO · 1 apify+exa · 1 duplicate merged · $0.05'
    # Google Maps' name, phone and address; Exa's email.
    assert table_rows(blocks)[1] == ["1", "Dental 1", "dental1.com", "team@dental1.com", "(303) 555-0101", "1 Pearl St",
                                     "apify+exa"]


def test_naming_one_source_runs_only_that_source(monkeypatch):
    apify_calls, exa_calls, _ = run({"keyword": "dentists", "location": "Boulder, CO", "sources": ["apify"]}, monkeypatch)
    assert len(apify_calls) == 1 and exa_calls == []
    apify_calls, exa_calls, _ = run({"keyword": "dentists", "location": "Boulder, CO", "sources": ["exa"]}, monkeypatch)
    assert apify_calls == [] and len(exa_calls) == 1


def test_count_is_passed_to_both_sources(monkeypatch):
    apify_calls, exa_calls, _ = run({"keyword": "dentists", "location": "Boulder, CO", "count": 5}, monkeypatch)
    assert apify_calls[0].max_places == 5 and exa_calls[0]["numResults"] == 5


def test_unknown_source_is_reported_and_skipped(monkeypatch):
    apify_calls, exa_calls, posts = run({"keyword": "dentists", "location": "Boulder, CO", "sources": ["clay"]}, monkeypatch)
    assert apify_calls == [] and exa_calls == []
    assert posts[0][2].splitlines() == [
        '0 leads for "dentists" in Boulder, CO · $0.00', "No leads found.", "⚠️ clay isn't available yet"]


def test_bad_input_skips_both_and_explains(monkeypatch):
    apify_calls, exa_calls, posts = run({"keyword": "dentists", "location": " "}, monkeypatch)
    assert apify_calls == [] and exa_calls == []
    assert "⚠️ Google Maps: location is empty" in posts[0][2] and "⚠️ Exa: location is empty" in posts[0][2]


def test_one_failing_source_does_not_stop_the_other(monkeypatch):
    apify = ApifyResult("run1", "SUCCEEDED", 0.04, [place(1)])
    _, _, posts = run({"keyword": "dentists", "location": "Boulder, CO"}, monkeypatch, apify,
                      exa_error=RuntimeError("timeout"))
    text = posts[0][2]
    assert text.splitlines()[0].startswith("1 leads") and "⚠️ Exa: Exa search failed: RuntimeError" in text


def test_failed_apify_run_is_reported(monkeypatch):
    _, _, posts = run({"keyword": "dentists", "location": "Boulder, CO", "sources": ["apify"]}, monkeypatch,
                      apify_error=ApifyRunError("Apify run run1 failed."))
    assert "⚠️ Google Maps: Apify run run1 failed." in posts[0][2]


def test_the_result_is_saved_before_the_table_posts(monkeypatch):
    order = []

    def fake_run_apify(config, client):
        return ApifyResult("run1", "SUCCEEDED", 0.04, [place(1)])

    async def save(state):
        order.append(("save", state["run_id"], [l.name for l in state["unique_leads"]], state["merged"]))

    async def post(channel, thread_ts, text, blocks=None):
        order.append(("post",))

    monkeypatch.setattr(graph_module, "run_apify", fake_run_apify)
    config = {"configurable": {"apify_client": lambda: object(), "exa_post": lambda u, b: exa_response(),
                               "post": post, "save": save}}
    asyncio.run(leadgen_graph.ainvoke({"channel": "C1", "thread_ts": "1.0", "run_id": 42, "keyword": "dentists",
                                       "location": "Boulder, CO"}, config))
    assert order == [("save", 42, ["Dental 1"], 0), ("post",)]


def test_a_failed_save_still_posts_the_table_with_a_warning(monkeypatch):
    posts = []

    async def broken_save(state):
        raise RuntimeError("db down")

    async def post(channel, thread_ts, text, blocks=None):
        posts.append(text)

    monkeypatch.setattr(graph_module, "run_apify", lambda config, client: ApifyResult("r", "SUCCEEDED", 0, [place(1)]))
    config = {"configurable": {"apify_client": lambda: object(), "exa_post": lambda u, b: exa_response(),
                               "post": post, "save": broken_save}}
    asyncio.run(leadgen_graph.ainvoke({"channel": "C1", "thread_ts": "1.0", "keyword": "dentists",
                                       "location": "Boulder, CO"}, config))
    assert "⚠️ Couldn't save this run: RuntimeError" in posts[0]
