"""Aggregator apply links: following an Adzuna or Jooble advert to the employer's address, storing it, and routing on it.

Offline: the HTTP client is a MockTransport, the warehouse a temporary file. No test reaches an aggregator."""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import httpx

from jobbot.contracts import Assessment, LinkResolution, Posting, Screening, StoredJob
from jobbot.managers import apply_manager, ops_manager, search_manager
from jobbot.resource_access import application_access, apply_links, raw_store
from jobbot.resource_access.job_store import JobStore
from jobbot.utilities import http
from tests.conftest import NOW, job

ADZUNA_PAGE = "https://www.adzuna.co.uk/jobs/details/77?utm_medium=api&utm_source=x"
LAND = "https://www.adzuna.co.uk/jobs/land/ad/77?aztt=tok&from_adp=1"
JOOBLE_PAGE = "https://jooble.org/desc/-55?ckey=ai"
GREENHOUSE = "https://job-boards.greenhouse.io/acme/jobs/123?gh_src=adzuna"
WAF = "<html><script>AwsWafIntegration.saveReferrer();</script></html>"


def advert_page(href: str) -> str:
    escaped = href.replace("&", "&amp;")
    return f'<html><body><a href="/jobs/north-west/it-jobs">more</a><a class="apply" href="{escaped}">Apply</a></body></html>'


def follow(handler, *, source="adzuna", url=ADZUNA_PAGE, ext_id="77"):
    stored = job(source=source, ext_id=ext_id, url=url)
    return http.run(lambda gw: apply_links.resolve(gw, stored, NOW), transport=httpx.MockTransport(handler))


def test_an_adzuna_advert_resolves_through_its_apply_link_and_a_redirect_to_the_employer(data_dir):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path.startswith("/jobs/details/"):
            return httpx.Response(200, text=advert_page(LAND))
        if request.url.path.startswith("/jobs/land/"):
            return httpx.Response(302, headers={"location": GREENHOUSE})
        return httpx.Response(200, text="<html>the advert</html>")

    result = follow(handler)
    assert (result.status, result.url) == ("resolved", GREENHOUSE)
    assert result.chain == [ADZUNA_PAGE, LAND, GREENHOUSE]
    assert seen == result.chain


def test_a_jooble_advert_resolves_through_its_away_link(data_dir):
    def handler(request):
        if request.url.host == "jooble.org" and request.url.path.startswith("/desc/"):
            return httpx.Response(200, text='<a href="https://jooble.org/away/-55?p=1">Apply</a>')
        if request.url.path.startswith("/away/"):
            return httpx.Response(301, headers={"location": "https://jobs.lever.co/acme/abc-123"})
        return httpx.Response(200, text="ok")

    result = follow(handler, source="jooble", url=JOOBLE_PAGE, ext_id="-55")
    assert (result.status, result.url) == ("resolved", "https://jobs.lever.co/acme/abc-123")


def test_a_stored_land_link_is_followed_without_loading_the_advert_page(data_dir):
    def handler(request):
        assert request.url.path.startswith("/jobs/land/") or request.url.host == "boards.greenhouse.io"
        if request.url.path.startswith("/jobs/land/"):
            return httpx.Response(302, headers={"location": "https://boards.greenhouse.io/acme/jobs/9"})
        return httpx.Response(200, text="ok")

    result = follow(handler, url="https://www.adzuna.co.uk/jobs/land/ad/77?se=abc&v=1")
    assert result.status == "resolved" and result.url == "https://boards.greenhouse.io/acme/jobs/9"


def test_a_bot_check_is_reported_as_blocked_and_never_worked_around(data_dir):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.startswith("/jobs/details/"):
            return httpx.Response(200, text=advert_page(LAND))
        return httpx.Response(202, headers={"x-amzn-waf-action": "challenge"}, text=WAF)

    result = follow(handler)
    assert result.status == "blocked" and result.url is None
    assert len(calls) == 2  # the page and the apply link; no second try, no other route round the check


def test_a_cloudflare_403_on_the_advert_page_is_blocked(data_dir):
    result = follow(
        lambda request: httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="Attention Required"),
        source="jooble",
        url=JOOBLE_PAGE,
    )
    assert result.status == "blocked"


def test_a_withdrawn_advert_is_gone_and_a_page_without_an_apply_link_has_no_link(data_dir):
    assert follow(lambda request: httpx.Response(410)).status == "gone"
    assert follow(lambda request: httpx.Response(200, text="<html>nothing to apply to</html>")).status == "no_link"


def test_a_network_failure_is_an_error_not_an_exception(data_dir):
    def handler(request):
        raise httpx.ConnectError("down")

    assert follow(handler).status == "error"


def test_an_employer_page_that_refuses_us_still_gives_the_address_the_redirect_pointed_at(data_dir):
    def handler(request):
        if request.url.path.startswith("/jobs/details/"):
            return httpx.Response(200, text=advert_page(LAND))
        if request.url.path.startswith("/jobs/land/"):
            return httpx.Response(302, headers={"location": GREENHOUSE})
        return httpx.Response(403, text="no bots")

    result = follow(handler)
    assert (result.status, result.url) == ("resolved", GREENHOUSE)


def test_a_redirect_loop_and_a_meta_refresh(data_dir):
    loop = follow(
        lambda request: httpx.Response(302, headers={"location": str(request.url)}), url="https://www.adzuna.co.uk/jobs/land/ad/1"
    )
    assert loop.status == "error"

    def handler(request):
        if request.url.path.startswith("/jobs/land/"):
            return httpx.Response(302, headers={"location": "https://track.example.test/c"})
        if request.url.host == "track.example.test":
            return httpx.Response(200, text=f'<meta http-equiv="refresh" content="0; url={GREENHOUSE}">')
        return httpx.Response(200, text="form")

    refreshed = follow(handler, url="https://www.adzuna.co.uk/jobs/land/ad/1")
    assert (refreshed.status, refreshed.url) == ("resolved", GREENHOUSE)


def test_an_address_that_is_not_the_aggregators_is_left_alone(data_dir):
    def handler(request):
        raise AssertionError("no request expected")

    assert follow(handler, url="https://example.test/jobs/1").status == "no_link"


def test_every_attempt_is_recorded_in_bronze_and_replays_to_the_same_result(data_dir):
    result = follow(lambda request: httpx.Response(410))
    [record] = raw_store.records(apply_links.KIND)
    assert (record.source, record.query["ext_id"]) == ("adzuna", "77")
    assert apply_links.parse_recorded(raw_store.read(record)) == result


# --- storage, caching and routing ------------------------------------------------------------------


def _add_aggregator(
    store: JobStore, ext_id: str, source: str = "adzuna", *, screened: bool = True, company: str | None = None
) -> StoredJob:
    page = ADZUNA_PAGE.replace("77", ext_id) if source == "adzuna" else f"https://jooble.org/desc/{ext_id}"
    with store.transaction():
        store.insert_job(
            Posting(source, ext_id, "Lead AI Engineer", company or f"Company {ext_id}", "Remote UK", page, "external", description="x"),
            Assessment(80, "ok"),
            NOW,
        )
        if screened:
            store.save_screening((source, ext_id), Screening(0.9, "senior", 3.0, 0.1, 100, "shortlist"))
    return store.find_job((source, ext_id))


class FakeLinks:
    AGGREGATORS = apply_links.AGGREGATORS

    def __init__(self, status="resolved", url=GREENHOUSE):
        self.status, self.url, self.calls = status, url, []

    async def resolve(self, gateway, stored, now=None):
        self.calls.append(stored.key)
        return LinkResolution(self.status, self.url if self.status == "resolved" else None)


def test_a_resolved_address_is_stored_on_the_job_and_chosen_for_routing(store):
    stored = _add_aggregator(store, "1")
    assert application_access.select_route(stored.route_url, stored.apply_type) is None  # the aggregator page: by hand
    fake = FakeLinks()
    counts = search_manager.resolve_links(store=store, links=fake, now=NOW)
    assert counts == {"resolved": 1}
    again = store.find_job(("adzuna", "1"))
    assert again.apply_url == GREENHOUSE and again.apply_status == "resolved" and again.url == stored.url  # url keeps the advert
    assert again.route_url == GREENHOUSE
    assert apply_manager._route_name(again) == "greenhouse"


def test_only_screened_shortlisted_aggregator_jobs_are_followed(store):
    _add_aggregator(store, "1")
    _add_aggregator(store, "2", screened=False)
    _add_aggregator(store, "3", "jooble")
    with store.transaction():  # a job from a source that is not an aggregator
        store.insert_job(
            Posting("reed", "9", "Lead AI Engineer", "Other", "Remote UK", "https://reed.test/9", "external"), Assessment(80, "ok"), NOW
        )
        store.save_screening(("reed", "9"), Screening(0.9, "senior", 3.0, 0.1, 100, "shortlist"))
    fake = FakeLinks()
    search_manager.resolve_links(store=store, links=fake, now=NOW)
    assert sorted(fake.calls) == [("adzuna", "1"), ("jooble", "3")]


def test_resolved_and_gone_are_final_but_blocked_is_tried_again_after_a_week(store):
    _add_aggregator(store, "1")
    _add_aggregator(store, "2")
    search_manager.resolve_links(store=store, links=FakeLinks("blocked"), now=NOW)
    again = FakeLinks("gone")
    assert search_manager.resolve_links(store=store, links=again, now=NOW + timedelta(days=3)) == {}  # cached
    assert again.calls == []
    assert search_manager.resolve_links(store=store, links=again, now=NOW + timedelta(days=8)) == {"gone": 2}
    assert search_manager.resolve_links(store=store, links=again, now=NOW + timedelta(days=30)) == {}  # gone is final
    assert store.find_job(("adzuna", "1")).apply_url is None


def test_the_limit_caps_how_many_jobs_are_followed_and_best_score_goes_first(store):
    _add_aggregator(store, "1")
    _add_aggregator(store, "2")
    store.save_screening(("adzuna", "2"), Screening(0.9, "senior", 3.0, 0.1, 150, "shortlist"))
    fake = FakeLinks()
    search_manager.resolve_links(1, store=store, links=fake, now=NOW)
    assert fake.calls == [("adzuna", "2")]


def test_an_offline_run_follows_nothing_and_stores_nothing(store):
    _add_aggregator(store, "1")
    with http.use_policy(http.Policy(offline=True)):
        assert search_manager.resolve_links(store=store, now=NOW) == {}
    assert store.find_job(("adzuna", "1")).apply_status == ""
    assert raw_store.records(apply_links.KIND) == []


def test_rebuild_restores_resolved_addresses_from_bronze(store, data_dir, monkeypatch):
    _add_aggregator(store, "1")
    _add_aggregator(store, "2")

    def handler(request):
        number = request.url.path.rsplit("/", 1)[-1]
        if request.url.path.startswith("/jobs/details/"):
            return httpx.Response(200, text=advert_page(LAND.replace("77", number)))
        if request.url.path == "/jobs/land/ad/1":
            return httpx.Response(302, headers={"location": GREENHOUSE})
        return httpx.Response(410)  # advert 2 is withdrawn

    real_run = http.run
    monkeypatch.setattr(http, "run", lambda fn, **_: real_run(fn, transport=httpx.MockTransport(handler)))
    search_manager.resolve_links(store=store, now=NOW)
    monkeypatch.setattr(http, "run", real_run)
    keys = [("adzuna", "1"), ("adzuna", "2")]
    live = {key: (store.find_job(key).apply_url, store.find_job(key).apply_status) for key in keys}
    assert live == {("adzuna", "1"): (GREENHOUSE, "resolved"), ("adzuna", "2"): (None, "gone")}

    rebuilt = JobStore(data_dir / "rebuilt.db")
    for ext_id in ("1", "2"):  # what replaying the recorded postings gives: the rows, with no resolution yet
        _add_aggregator(rebuilt, ext_id, screened=False)
    assert ops_manager.replay_silver(store=rebuilt)["apply_links"] == 2
    assert {key: (rebuilt.find_job(key).apply_url, rebuilt.find_job(key).apply_status) for key in keys} == live
    rebuilt.close()


def test_an_older_warehouse_gains_the_apply_columns_without_losing_rows(data_dir):
    path = data_dir / "old.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    first = JobStore(path)
    _add_aggregator(first, "1")
    first.close()
    conn = sqlite3.connect(path)  # the warehouse as it was before these columns existed
    for column in ("apply_url", "apply_status", "apply_checked"):
        conn.execute(f"alter table job_sources drop column {column}")
    conn.commit()
    conn.close()
    store = JobStore(path)
    columns = {row["name"] for row in store._conn.execute("pragma table_info(job_sources)")}
    assert {"apply_url", "apply_status", "apply_checked"} <= columns
    assert store.find_job(("adzuna", "1")).url.startswith("https://www.adzuna.co.uk/jobs/details/1")
    store.close()
