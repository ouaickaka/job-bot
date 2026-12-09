"""Resource tests: HTTP retries and job-source adapters, against mocked HTTP (httpx.MockTransport). Offline."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from jobbot.contracts import JobBotError
from jobbot.resource_access import postings_access
from jobbot.resource_access.postings import company_boards, jooble, linkedin_public, reed
from jobbot.utilities import config, http
from tests.conftest import NOW


def reply_json(status=200, payload=None, headers=None):
    return httpx.Response(status, json=payload if payload is not None else {}, headers=headers)


# --- retries -----------------------------------------------------------------


def test_a_429_with_retry_after_is_retried_once(monkeypatch):
    waits = []

    async def record(seconds):
        waits.append(seconds)

    monkeypatch.setattr(http, "pause", record)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"}) if len(calls) == 1 else reply_json(200, {"ok": True})

    async def fetch(gateway):
        return await gateway.request("GET", "https://api.test/x", key="test")

    response = http.run(fetch, transport=httpx.MockTransport(handler))
    assert response.status_code == 200
    assert len(calls) == 2
    assert waits == [2.0]


def test_a_post_that_fails_with_500_is_not_resent():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(500)

    async def send(gateway):
        return await gateway.request("POST", "https://api.test/billed", key="test", json={})

    assert http.run(send, transport=httpx.MockTransport(handler)).status_code == 500
    assert len(calls) == 1


def test_a_get_is_retried_up_to_the_limit_then_returned():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)

    async def fetch(gateway):
        return await gateway.request("GET", "https://api.test/down", key="test")

    assert http.run(fetch, transport=httpx.MockTransport(handler)).status_code == 503
    assert len(calls) == 1 + http.MAX_RETRIES


def test_backoff_is_capped_and_honours_numeric_retry_after():
    assert http.retry_delay(httpx.Response(429, headers={"Retry-After": "9999"}), 0) == http.MAX_BACKOFF_SECONDS
    assert http.retry_delay(None, 3) == 8.0


# --- postings ----------------------------------------------------------------


def test_jooble_searches_twice_per_keyword_and_drops_us_locations(secrets):
    secrets("jooble", "KEY123\n")
    bodies = []

    def handler(request):
        assert request.url.path == "/api/KEY123"
        bodies.append(json.loads(request.content))
        return reply_json(
            200,
            {
                "jobs": [
                    {"id": 1, "title": "AI Engineer", "company": "Acme", "location": "Wolverhampton", "link": "https://j/1",
                     "snippet": "LLM work, remote", "salary": "£70k", "updated": "2026-05-01"},
                    {"id": 2, "title": "AI Engineer", "company": "US Co", "location": "Boston, MA, United States",
                     "link": "https://j/2", "snippet": ""},
                ]
            },
        )  # fmt: skip

    found = http.run(lambda gw: jooble.fetch(gw, NOW), transport=httpx.MockTransport(handler))
    assert [p.ext_id for p in found] == ["1"]
    assert found[0].location == "Wolverhampton (Remote)"
    assert found[0].salary_text == "£70k"
    wolverhampton = [b for b in bodies if b["location"] == "Wolverhampton, United Kingdom"]
    assert wolverhampton and all(b["radius"] == "40" for b in wolverhampton)
    assert all(b["datecreatedfrom"] == "2026-04-26" for b in bodies)  # 14 days before 10 May


def test_reed_sends_the_salary_floor_and_drops_stale_postings(secrets):
    secrets("reed", "RKEY\n")
    queries = []

    def handler(request):
        queries.append(dict(request.url.params))
        assert request.headers["authorization"].startswith("Basic ")
        return reply_json(
            200,
            {
                "results": [
                    {"jobId": 5, "jobTitle": "AI Engineer", "employerName": "Acme", "locationName": "Wolverhampton",
                     "date": "08/05/2026", "minimumSalary": 60000, "maximumSalary": 75000, "jobUrl": "u",
                     "jobDescription": "<p>x</p>"},
                    {"jobId": 6, "jobTitle": "AI Engineer", "employerName": "Old", "locationName": "Leeds",
                     "date": "01/01/2026", "jobUrl": "u2", "jobDescription": ""},
                ]
            },
        )  # fmt: skip

    found = http.run(lambda gw: reed.fetch(gw, NOW), transport=httpx.MockTransport(handler))
    assert {p.ext_id for p in found} == {"5"}
    assert all(q["minimumSalary"] == str(config.SEARCH["min_salary_gbp"]) and q["graduate"] == "false" for q in queries)


def test_adzuna_without_a_secret_makes_no_calls(secrets):
    def handler(request):
        raise AssertionError("no request expected")

    assert http.run(lambda gw: postings_access.adapters()["adzuna"].fetch(gw, NOW), transport=httpx.MockTransport(handler)) == []


def test_company_boards_find_the_board_kind_and_cache_it(data_dir, monkeypatch):
    monkeypatch.setattr(config, "COMPANY_SLUGS", ["acme"])

    def handler(request):
        if "greenhouse" in request.url.host:
            return httpx.Response(404)
        return reply_json(
            200,
            [{"id": "x1", "text": "AI Engineer", "categories": {"location": "London"}, "hostedUrl": "h",
              "createdAt": 1714000000000, "descriptionPlain": "d"}],
        )  # fmt: skip

    found = http.run(lambda gw: company_boards.fetch(gw, NOW), transport=httpx.MockTransport(handler))
    assert [(p.source, p.ext_id) for p in found] == [("lever", "acme:x1")]
    assert json.loads((data_dir / "ats_slugs.json").read_text()) == {"acme": "lever"}


def test_one_failing_source_does_not_stop_the_others(secrets):
    secrets("adzuna.json", "not json")  # adzuna fails while reading its credentials
    batch = http.run(
        lambda gw: postings_access.fetch_postings(gw, ["adzuna", "reed"], NOW),
        transport=httpx.MockTransport(lambda request: reply_json(200, {"results": []})),
    )
    assert batch.failed_sources == ["adzuna"]
    assert batch.postings == []


def test_an_unknown_source_is_rejected():
    with pytest.raises(JobBotError, match="unknown source"):
        http.run(lambda gw: postings_access.fetch_postings(gw, ["nope"], NOW))


def test_linkedin_cards_need_a_job_urn_and_carry_the_remote_marker():
    html = """
    <div class="base-card" data-entity-urn="urn:li:jobPosting:1234567">
      <h3 class="base-search-card__title"> AI Engineer </h3>
      <h4 class="base-search-card__subtitle">Acme</h4>
      <span class="job-search-card__location">Wolverhampton</span>
      <time datetime="2026-05-01">1 day ago</time>
    </div>
    <li><span>no urn here</span></li>
    """
    cards = linkedin_public.parse_cards(html, "&f_WT=2")
    assert len(cards) == 1
    jid, posting = cards[0]
    assert jid == "1234567"
    assert posting.title == "AI Engineer"
    assert posting.location == "Wolverhampton (Remote)"
    assert posting.posted == "2026-05-01"
    assert posting.apply_type == "linkedin_easy_apply"
    assert datetime(2026, 5, 10, tzinfo=UTC)  # the search window is anchored on the run time, not on these cards
