import pytest

from leadgen.dedupe import dedupe, phone_key
from leadgen.exa_source import (EXCLUDED_DOMAINS, ExaRunError, business_name, configure_exa, first_email, first_phone,
                                run_exa)
from leadgen.schema import Lead


# ---------- Exa ----------

def test_configure_builds_the_request_like_the_shipped_pipeline():
    body = configure_exa(" photographers ", "New York, NY").request_body()
    assert body["query"] == "photographers in New York, NY"
    assert (body["type"], body["category"], body["numResults"]) == ("auto", "company", 10)
    assert "yelp.com" in body["excludeDomains"] and body["excludeDomains"] == EXCLUDED_DOMAINS
    assert body["contents"]["text"]["maxCharacters"] == 3000


@pytest.mark.parametrize("kwargs, message", [
    ({"keyword": "", "location": "NYC"}, "keyword is empty"),
    ({"keyword": "x", "location": " "}, "location is empty"),
    ({"keyword": "x", "location": "NYC", "num_results": 0}, "num_results"),
])
def test_configure_refuses_bad_input(kwargs, message):
    with pytest.raises(ValueError, match=message):
        configure_exa(**kwargs)


def test_contacts_are_read_from_page_text():
    text = "Logo logo@2x.png · Call +1 (718) 991-8588 · Email studio@illusionphoto.com."
    assert first_email(text) == "studio@illusionphoto.com"
    assert first_phone(text) == "(718) 991-8588"
    assert first_email("no contact here") is None and first_phone("call us") is None


def test_business_name_is_the_short_part_of_the_title():
    assert business_name("Home - Illusion Photo NYC", "https://x.com") == "Illusion Photo NYC"
    assert business_name("Sweet 16 Photographer NJ & NYC | FJA Photography", "u") == "FJA Photography"
    assert business_name("", "https://x.com") == "https://x.com"


def test_run_maps_results_and_reads_the_cost():
    def post(url, body):
        assert url == "https://api.exa.ai/search"
        return {"results": [{"url": "https://a.com", "title": "A Studio", "text": "a@a.com"}, {"title": "no url"}],
                "costDollars": {"total": 0.007}}

    result = run_exa(configure_exa("x", "NYC"), post)
    assert result.cost_usd == 0.007
    assert result.leads == [Lead("exa", "A Studio", website="https://a.com", email="a@a.com", source_url="https://a.com")]


def test_run_reports_errors_without_details_of_the_key():
    def boom(url, body):
        raise RuntimeError("401 for key sk-123")

    with pytest.raises(ExaRunError, match="RuntimeError") as caught:
        run_exa(configure_exa("x", "NYC"), boom)
    assert "sk-123" not in str(caught.value)
    with pytest.raises(ExaRunError, match="bad request"):
        run_exa(configure_exa("x", "NYC"), lambda url, body: {"error": "bad request"})


# ---------- dedupe ----------

def test_phone_key_compares_digits_only():
    assert phone_key("(303) 555-0101") == phone_key("+1 303.555.0101") == "3035550101"
    assert phone_key("555-0101") is None and phone_key(None) is None


def test_same_phone_merges_and_keeps_google_maps_fields_first():
    leads = [Lead("exa", "Dental One", "https://dental1.com", "303.555.0101", email="team@dental1.com"),
             Lead("apify", "Dental 1", "https://dental1.com/", "(303) 555-0101", "1 Pearl St")]
    unique, merged = dedupe(leads)
    assert merged == 1
    assert unique == [Lead("apify+exa", "Dental 1", "https://dental1.com/", "(303) 555-0101", "1 Pearl St",
                           email="team@dental1.com")]


def test_same_email_merges_case_insensitively():
    unique, merged = dedupe([Lead("apify", "A", email="Hi@A.com"), Lead("exa", "A Co", email="hi@a.com")])
    assert merged == 1 and unique[0].source == "apify+exa"


def test_matches_chain_across_email_and_phone():
    leads = [Lead("apify", "A", phone="(303) 555-0101"),
             Lead("exa", "A web", phone="303-555-0101", email="a@a.com"),
             Lead("exa", "A blog", email="a@a.com")]
    unique, merged = dedupe(leads)
    assert merged == 2 and len(unique) == 1


def test_different_contacts_or_missing_contacts_are_not_merged():
    leads = [Lead("apify", "A", phone="(303) 555-0101"), Lead("apify", "B", phone="(303) 555-0102"),
             Lead("exa", "C"), Lead("exa", "D")]
    unique, merged = dedupe(leads)
    assert merged == 0 and [l.name for l in unique] == ["A", "B", "C", "D"]
