"""Engine tests: paging rules and what may leave the server. Pure, offline."""

import pytest

from jobbot.contracts import JobBotError
from jobbot.engines import disclosure_engine as disclosure
from jobbot.engines import search_engine as search


def test_pages_follow_next_cursor_until_the_end():
    items = list(range(7))
    first, cursor = search.page(items, None, 3)
    second, cursor = search.page(items, cursor, 3)
    last, cursor = search.page(items, cursor, 3)
    assert (first, second, last, cursor) == ([0, 1, 2], [3, 4, 5], [6], None)


@pytest.mark.parametrize("limit", [0, 51, "ten"])
def test_limits_outside_one_to_fifty_are_refused(limit):
    with pytest.raises(JobBotError, match="limit must be"):
        search.page([1], None, limit)


def test_a_garbage_cursor_is_refused_with_a_fix():
    with pytest.raises(JobBotError, match="next_cursor"):
        search.page([1, 2], "not-a-cursor!!", 1)


def test_dates_must_be_iso():
    assert search.parse_date("2026-05-01") == "2026-05-01"
    with pytest.raises(JobBotError, match="YYYY-MM-DD|2026-05-01"):
        search.parse_date("1 May", "since")


@pytest.mark.parametrize(
    ("location", "work"),
    [("Remote (UK)", "remote"), ("Hybrid, London", "hybrid"), ("Wolverhampton", "unspecified")],
)
def test_work_pattern_comes_only_from_the_advert(location, work):
    assert search.classify_work(location) == work


def test_redaction_covers_email_phone_and_the_owner_own_contacts():
    text = "Mail hr@acme.test, call 07700 900123 or ouaickaka@icloud.com / 07739049134."
    redacted = disclosure.redact(text)
    assert "@" not in redacted and "07700" not in redacted and "07739049134" not in redacted
    assert redacted.count("[redacted]") == 4


def test_clean_text_strips_scripts_and_tags_then_truncates_and_says_so():
    html = "<p>Hello <b>world</b></p><script>alert('x')</script>" + " lorem" * 200
    text, truncated = disclosure.clean_text(html, 40)
    assert "alert" not in text and "<" not in text
    assert truncated is True and len(text) <= 40


def test_scrub_reaches_nested_structures():
    value = {"rows": [{"contact": "hr@acme.test"}], "count": 2}
    assert disclosure.scrub(value) == {"rows": [{"contact": "[redacted]"}], "count": 2}
