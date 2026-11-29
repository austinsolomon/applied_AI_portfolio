from types import SimpleNamespace

import pytest

from leadgen.apify_config import ACTOR, configure_apify
from leadgen.apify_run import ApifyRunError, run_apify


def place(n, **extra):
    return {
        "title": f"Planner {n}",
        "website": f"https://planner{n}.com",
        "phone": f"(303) 555-01{n:02d}",
        "address": f"{n} Main St, Denver, CO",
        "city": "Denver",
        "categoryName": "Financial planner",
        "url": f"https://maps.google.com/?cid={n}",
        "placeId": f"place{n}",
        **extra,
    }


class FakeApify:
    """Stands in for ApifyClient. `statuses` are what each successive status check returns."""

    def __init__(self, statuses, items, cost=0.04):
        self.statuses = list(statuses)
        self.items = items
        self.cost = cost
        self.started_with = None
        self.aborted = False
        self.read_limit = None

    def _run(self, status):
        return {"id": "run1", "status": status, "defaultDatasetId": "ds1", "usageTotalUsd": self.cost}

    def actor(self, actor_id):
        assert actor_id == ACTOR
        return SimpleNamespace(start=self._start)

    def _start(self, run_input, **options):
        self.started_with = (run_input, options)
        return self._run("RUNNING")

    def run(self, run_id):
        assert run_id == "run1"
        return SimpleNamespace(get=self._get, abort=self._abort)

    def _get(self):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return self._run(status)

    def _abort(self):
        self.aborted = True
        return self._run("ABORTED")

    def dataset(self, dataset_id):
        assert dataset_id == "ds1"

        def list_items(limit):
            self.read_limit = limit
            return SimpleNamespace(items=self.items[:limit])

        return SimpleNamespace(list_items=list_items)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


CONFIG = configure_apify("CFP financial planner", "Denver, CO")


def run(fake):
    clock = FakeClock()
    return run_apify(CONFIG, fake, sleep=clock.sleep, clock=clock)


def test_successful_run_returns_ten_places_and_the_cost():
    fake = FakeApify(["RUNNING", "SUCCEEDED"], [place(n) for n in range(1, 13)])
    result = run(fake)

    run_input, options = fake.started_with
    assert run_input["locationQuery"] == "Denver, CO"
    assert options == {"max_total_charge_usd": 0.50, "max_items": 10, "timeout_secs": 180}
    assert result.status == "SUCCEEDED"
    assert result.cost_usd == 0.04
    assert fake.read_limit == 10
    assert len(result.places) == 10
    first = result.places[0]
    assert (first.name, first.website, first.phone, first.city) == (
        "Planner 1", "https://planner1.com", "(303) 555-0101", "Denver")
    assert not fake.aborted


def test_run_still_going_at_the_deadline_is_aborted_and_keeps_its_places():
    fake = FakeApify(["RUNNING"], [place(1), place(2)])
    result = run(fake)

    assert fake.aborted
    assert result.status == "ABORTED"
    assert [p.name for p in result.places] == ["Planner 1", "Planner 2"]


def test_failed_run_raises_an_error_naming_the_run():
    fake = FakeApify(["FAILED"], [])
    with pytest.raises(ApifyRunError, match="run1"):
        run(fake)


def test_items_without_a_name_are_skipped():
    fake = FakeApify(["SUCCEEDED"], [place(1), place(2, title=""), {"website": "x.com"}])
    result = run(fake)
    assert [p.name for p in result.places] == ["Planner 1"]
