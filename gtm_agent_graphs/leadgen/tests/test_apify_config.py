import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apify_config import ACTOR, configure_apify  # noqa: E402


def test_defaults_give_a_small_capped_run():
    config = configure_apify("CFP financial planner", "Denver, CO")
    assert ACTOR == "compass/crawler-google-places"
    assert config.run_input() == {
        "searchStringsArray": ["CFP financial planner"],
        "locationQuery": "Denver, CO",
        "maxCrawledPlacesPerSearch": 10,
        "language": "en",
    }
    assert config.start_options() == {
        "max_total_charge_usd": 0.50,
        "max_items": 10,
        "timeout_secs": 180,
    }


def test_whitespace_from_slack_is_trimmed():
    config = configure_apify("  dentists ", "\tBoulder, CO\n")
    assert config.run_input()["searchStringsArray"] == ["dentists"]
    assert config.run_input()["locationQuery"] == "Boulder, CO"


def test_max_places_sets_both_the_search_and_the_item_cap():
    config = configure_apify("dentists", "Boulder, CO", max_places=5)
    assert config.run_input()["maxCrawledPlacesPerSearch"] == 5
    assert config.start_options()["max_items"] == 5


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"keyword": " ", "location": "Denver, CO"}, "keyword is empty"),
        ({"keyword": "dentists", "location": ""}, "location is empty"),
        ({"keyword": "dentists", "location": "Denver, CO", "max_places": 0}, "max_places"),
        ({"keyword": "dentists", "location": "Denver, CO", "max_places": 500}, "max_places"),
        ({"keyword": "dentists", "location": "Denver, CO", "max_charge_usd": 0}, "max_charge_usd"),
        ({"keyword": "dentists", "location": "Denver, CO", "max_charge_usd": 50}, "max_charge_usd"),
        ({"keyword": "dentists", "location": "Denver, CO", "timeout_secs": 0}, "timeout_secs"),
    ],
)
def test_bad_input_is_refused(kwargs, message):
    with pytest.raises(ValueError, match=message):
        configure_apify(**kwargs)
