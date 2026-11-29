from leadgen.deliver import domain, format_leads
from leadgen.schema import Lead

LEADS = [
    Lead("apify", "Illusion Photo", "http://www.illusionphotonyc.com/", "(718) 991-8588", "1641 Westchester Ave"),
    Lead("apify", "Atèpá Media", None, None, None),
]


def test_domain_is_short_and_readable():
    assert domain("http://www.illusionphotonyc.com/?y_source=abc") == "illusionphotonyc.com"
    assert domain("https://kestonduke.photoshelter.com/") == "kestonduke.photoshelter.com"
    assert domain("example.com") == "example.com"


def test_message_is_a_summary_plus_one_table():
    text, blocks = format_leads("photographers", "New York, NY", LEADS, [("apify", 0.04)], [])
    assert [b["type"] for b in blocks] == ["section", "table"]
    assert blocks[0]["text"]["text"] == '*2 leads for "photographers" in New York, NY · 2 apify · $0.04*'
    header, first, second = blocks[1]["rows"]
    assert [c["text"] for c in header] == ["#", "Business", "Website", "Email", "Phone", "Address", "Source"]
    assert first[2]["elements"][0]["elements"][0] == {"type": "link", "url": "http://www.illusionphotonyc.com/",
                                                       "text": "illusionphotonyc.com"}
    assert [c.get("text") for c in second] == ["2", "Atèpá Media", "—", "—", "—", "—", "apify"]
    # Every column has an explicit setting (null/empty settings can make Slack reject the table).
    assert all(setting for setting in blocks[1]["column_settings"])
    assert len(blocks[1]["column_settings"]) == 7
    assert text.splitlines()[1] == "1. Illusion Photo · illusionphotonyc.com · (718) 991-8588 · 1641 Westchester Ave · apify"


def test_problems_show_under_the_table():
    _, blocks = format_leads("dentists", "Boulder, CO", LEADS[:1], [], ["exa isn't available yet"])
    assert blocks[-1] == {"type": "context", "elements": [{"type": "mrkdwn", "text": "⚠️ exa isn't available yet"}]}


def test_no_leads_means_no_table():
    text, blocks = format_leads("dentists", "Nowhere", [], [], ["Google Maps: location is empty"])
    assert [b["type"] for b in blocks] == ["section", "section", "context"]
    assert "No leads found." in text


def test_rows_are_capped_at_slacks_limit():
    many = [Lead("apify", f"Biz {n}") for n in range(150)]
    _, blocks = format_leads("x", "y", many, [], [])
    table = next(b for b in blocks if b["type"] == "table")
    assert len(table["rows"]) == 100  # header + 99
    assert "showing the first 99 of 150 leads" in blocks[-1]["elements"][0]["text"]


def test_summary_names_the_rep_when_not_admin():
    text, blocks = format_leads("dentists", "Denver, CO", LEADS[:1], [("apify", 0.04)], [], persona="repB")
    assert text.splitlines()[0] == '1 leads for "dentists" in Denver, CO · 1 apify · $0.04 · for repB'
    admin_text, _ = format_leads("dentists", "Denver, CO", LEADS[:1], [("apify", 0.04)], [])
    assert "for admin" not in admin_text
