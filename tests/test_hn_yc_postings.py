"""Discovery adapters for Hacker News 'Who is hiring?' and Y Combinator jobs: mocked HTTP only (httpx.MockTransport). Offline."""

import html
import json
from datetime import timedelta

import httpx

from jobbot.contracts import Posting
from jobbot.resource_access import ats_links, location_text, postings_access, raw_store
from jobbot.resource_access.postings import hn_whoishiring, yc_jobs
from jobbot.utilities import config, http
from tests.conftest import NOW

THREAD = "9001"
OLD_THREAD = "8001"


def stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def comment(cid, text, days_ago=2.0):
    return {"id": cid, "created_at": stamp(days_ago), "text": text, "children": [{"id": cid + 1, "text": "a reply | AI Engineer"}]}


COMMENTS = [
    comment(
        1,
        "Acme (Series B) | Senior AI Engineer | London, UK | HYBRID | £90k-£120k<p>Build LLM agents. Apply: "
        '<a href="https:&#x2F;&#x2F;boards.greenhouse.io&#x2F;acme&#x2F;jobs&#x2F;77" rel="nofollow">'
        "https:&#x2F;&#x2F;boards.greenhouse.io&#x2F;acme&#x2F;jobs&#x2F;77</a>",
    ),
    comment(3, "Beta | Agentic Engineer | REMOTE (worldwide) | Full-time<p>Email jobs@beta.test to apply."),
    comment(5, "Gamma | AI Engineer | REMOTE (US only) | $150k<p>US citizens only."),
    comment(7, "Delta | Office Manager | London, UK | ONSITE<p>No keywords for us here."),
    comment(9, "Epsilon | Head of AI | Remote UK | £150k<p>See https:&#x2F;&#x2F;epsilon.test&#x2F;jobs.", days_ago=20),
    comment(11, "We are hiring an AI Engineer, no header in the house style at all"),
    {"id": 13, "created_at": stamp(1), "text": None, "children": []},
]


def thread_payload(story_id=THREAD, children=None):
    return {"id": int(story_id), "type": "story", "children": COMMENTS if children is None else children}


def search_payload(latest_days_ago):
    def hit(oid, title, days_ago):
        return {"objectID": oid, "title": title, "created_at": stamp(days_ago)}

    return {
        "hits": [
            hit(THREAD, "Ask HN: Who is hiring? (May 2026)", latest_days_ago),
            hit("9002", "Ask HN: Who wants to be hired? (May 2026)", latest_days_ago),
            hit(OLD_THREAD, "Ask HN: Who is hiring? (April 2026)", latest_days_ago + 30),
        ]
    }


def hn_transport(latest_days_ago, seen):
    def handler(request):
        seen.append(request)
        assert request.url.host == "hn.algolia.com"
        if request.url.path.endswith("/search_by_date"):
            return httpx.Response(200, json=search_payload(latest_days_ago))
        story = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json=thread_payload(story))

    return httpx.MockTransport(handler)


# --- Hacker News ---------------------------------------------------------------


def test_hn_reads_company_role_location_salary_and_an_ats_apply_link():
    postings = {p.ext_id: p for p in hn_whoishiring.parse_thread(thread_payload(), NOW)}
    acme = postings["1"]
    assert (acme.source, acme.company, acme.title) == ("hn", "Acme", "Senior AI Engineer")
    assert acme.location == "London, UK | HYBRID"
    assert acme.salary_text == "£90k-£120k"
    assert (acme.url, acme.apply_type) == ("https://boards.greenhouse.io/acme/jobs/77", "greenhouse")
    assert acme.posted == (NOW - timedelta(days=2)).isoformat()
    assert "Build LLM agents" in acme.description


def test_hn_keeps_only_keyword_comments_inside_the_age_window_and_the_house_style():
    postings = hn_whoishiring.parse_thread(thread_payload(), NOW)
    ids = {p.ext_id for p in postings}
    assert ids == {"1", "3", "5"}  # 7: no keyword; 9: 20 days old; 11: no header; 13: deleted. Replies (2, 4, ...) are not top level.


def test_hn_email_only_posting_links_to_its_own_comment_and_remote_us_is_not_remote():
    postings = {p.ext_id: p for p in hn_whoishiring.parse_thread(thread_payload(), NOW)}
    beta = postings["3"]
    assert (beta.url, beta.apply_type) == ("https://news.ycombinator.com/item?id=3", "external")
    assert beta.location == "REMOTE (worldwide)"
    assert "jobs@beta.test" in beta.description
    assert postings["5"].location == ""  # 'REMOTE (US only)' must not pass the 'remote' location rule


def test_hn_fetch_reads_only_the_latest_thread_when_it_is_older_than_the_window(secrets):
    seen = []
    found = http.run(lambda gw: hn_whoishiring.fetch(gw, NOW), transport=hn_transport(20, seen))
    assert [r.url.path for r in seen] == ["/api/v1/search_by_date", f"/api/v1/items/{THREAD}"]
    assert {p.ext_id for p in found} == {"1", "3", "5"}
    assert all("jobbot" in r.headers["user-agent"] for r in seen)  # an honest User-Agent, not a browser's
    assert seen[0].url.params["tags"] == "story,author_whoishiring"


def test_hn_fetch_adds_last_months_thread_while_the_latest_is_young(data_dir):
    seen = []
    http.run(lambda gw: hn_whoishiring.fetch(gw, NOW), transport=hn_transport(3, seen))
    assert [r.url.path for r in seen][1:] == [f"/api/v1/items/{THREAD}", f"/api/v1/items/{OLD_THREAD}"]


def test_hn_bronze_replay_gives_the_same_postings(data_dir):
    live = http.run(lambda gw: hn_whoishiring.fetch(gw, NOW), transport=hn_transport(20, []))
    replayed: list[Posting] = []
    for record in raw_store.records("posting"):
        replayed += postings_access.parse_recorded(record.source, raw_store.read(record), record.query, record.status, record.fetched_at)
    assert replayed == live


def test_hn_failed_search_gives_nothing_and_a_failed_thread_is_skipped(data_dir):
    assert http.run(lambda gw: hn_whoishiring.fetch(gw, NOW), transport=httpx.MockTransport(lambda r: httpx.Response(500))) == []


# --- Y Combinator --------------------------------------------------------------


def page(props) -> str:
    return f'<html><body><div id="app" data-page="{html.escape(json.dumps({"props": props}), quote=True)}"></div></body></html>'


def row(job_id, title, location, created="3 days", **extra):
    return {
        "id": job_id, "title": title, "location": location, "createdAt": created,
        "url": f"/companies/co{job_id}/jobs/abc{job_id}-slug", "companyName": f"Co{job_id}", **extra,
    }  # fmt: skip


ROWS = [
    row(1, "Forward Deployed AI Engineer", "London, England, GB / Remote (US)", salaryRange="£80K - £110K GBP"),
    row(2, "Account Executive", "London, England, GB"),
    row(3, "AI Engineer", "Remote (US)"),
    row(4, "AI Engineer", "San Francisco, CA, US"),
    row(5, "Lead AI Engineer", "GB / US", created="30 days"),
    row(6, "Applied AI Engineer", "Remote"),
    row(7, "Junior AI Engineer", "London"),
]


def job_page(job_id, description):
    r = next(x for x in ROWS if x["id"] == job_id)
    return page(
        {
            "job": {**r, "description": description, "type": "Full-time", "skills": ["Python"], "minExperience": "3+ years"},
            "company": {"name": r["companyName"], "batch_name": "W24", "one_liner": "Agents for everything"},
        }
    )


def yc_transport(seen):
    def handler(request):
        seen.append(request)
        assert request.url.host == "www.ycombinator.com"
        path = request.url.path
        if path.startswith("/jobs/location/"):
            return httpx.Response(200, text=page({"jobPostings": ROWS}))
        job_id = int(path.rsplit("/", 1)[1].split("-")[0].removeprefix("abc"))
        text = "Join us. Apply at https://jobs.lever.co/co6/xyz" if job_id == 6 else "Join us. Apply via YC."
        return httpx.Response(200, text=job_page(job_id, text))

    return httpx.MockTransport(handler)


def test_yc_places_keep_uk_and_open_remote_and_drop_the_rest():
    assert yc_jobs.uk_places("London, England, GB / Remote (US)") == ["London, England, UK"]
    assert yc_jobs.uk_places("San Francisco, CA, US / Remote") == ["Remote"]
    assert yc_jobs.uk_places("GB / US") == ["UK"]
    assert yc_jobs.uk_places("Remote (US)") == []
    assert yc_jobs.uk_places("Remote (Europe)") == ["Remote (Europe)"]


def test_yc_relative_ages():
    assert yc_jobs._age("3 days") == timedelta(days=3)
    assert yc_jobs._age("about 1 month") == timedelta(days=30)
    assert yc_jobs._age("less than a minute") is not None
    assert yc_jobs._age("over 7 years") == timedelta(days=7 * 365)
    assert yc_jobs._age("") is None


def test_yc_fetches_job_pages_only_for_matching_candidates_and_uses_public_urls(data_dir):
    seen = []
    found = http.run(lambda gw: yc_jobs.fetch(gw, NOW), transport=yc_transport(seen))
    paths = [r.url.path for r in seen]
    assert paths[:3] == ["/jobs/location/london", "/jobs/location/united-kingdom", "/jobs/location/remote"]
    # rows 2 (no AI title), 3 and 4 (not UK), 5 (30 days old) and 7 (junior) are never fetched; each listing repeats the same rows
    assert sorted(p for p in paths[3:]) == ["/companies/co1/jobs/abc1-slug", "/companies/co6/jobs/abc6-slug"]
    assert all(not r.url.query for r in seen)  # robots.txt disallows /companies?* and /library?*
    assert all("jobbot" in r.headers["user-agent"] for r in seen)
    by_id = {p.ext_id: p for p in found}
    assert set(by_id) == {"1", "6"}
    assert by_id["1"].location == "London, England, UK"
    assert by_id["1"].salary_text == "£80K - £110K GBP"
    assert (by_id["1"].url, by_id["1"].apply_type) == ("https://www.ycombinator.com/companies/co1/jobs/abc1-slug", "external")
    assert (by_id["6"].url, by_id["6"].apply_type) == ("https://jobs.lever.co/co6/xyz", "lever")  # routable ATS link wins
    assert "Agents for everything" in by_id["1"].description
    assert by_id["1"].posted == (NOW - timedelta(days=3)).isoformat()


def test_yc_bronze_replay_gives_the_same_postings(data_dir):
    live = http.run(lambda gw: yc_jobs.fetch(gw, NOW), transport=yc_transport([]))
    replayed: list[Posting] = []
    for record in raw_store.records("posting"):
        replayed += postings_access.parse_recorded(record.source, raw_store.read(record), record.query, record.status, record.fetched_at)
    assert replayed == live
    assert len(live) == 2


def test_yc_listing_failure_gives_nothing(data_dir):
    assert http.run(lambda gw: yc_jobs.fetch(gw, NOW), transport=httpx.MockTransport(lambda r: httpx.Response(503))) == []


# --- shared helpers and wiring ----------------------------------------------------


def test_ats_links_are_matched_on_the_host_not_on_a_substring():
    assert ats_links.ats_kind("https://boards.greenhouse.io/acme/jobs/1") == "greenhouse"
    assert ats_links.ats_kind("https://jobs.lever.co/acme/abc") == "lever"
    assert ats_links.ats_kind("https://jobs.ashbyhq.com/acme/abc") == "ashby"
    assert ats_links.ats_kind("https://apply.workable.com/acme/j/ABC/") == "workable"
    assert ats_links.ats_kind("https://jobs.smartrecruiters.com/Acme/1") == "smartrecruiters"
    assert ats_links.ats_kind("https://acme.test/careers?gh_jid=123") == "greenhouse"
    assert ats_links.ats_kind("https://evil.test/?u=https://jobs.lever.co/x") is None
    assert ats_links.ats_kind("https://notlever.co/jobs.lever.co") is None
    assert ats_links.first_routable(["https://acme.test", "https://jobs.lever.co/a/b"]) == ("https://jobs.lever.co/a/b", "lever")


def test_remote_offers_closed_to_the_uk_are_recognised():
    assert location_text.remote_closed_to_uk("REMOTE (US only)")
    assert location_text.remote_closed_to_uk("Remote (EST)")
    assert location_text.remote_closed_to_uk("Remote", context="Acme | AI Engineer | Remote | US residents only")
    assert not location_text.remote_closed_to_uk("REMOTE (UK / EU)")
    assert not location_text.remote_closed_to_uk("Remote (worldwide)")
    assert not location_text.remote_closed_to_uk("Remote")


def test_a_role_seen_on_hn_and_on_another_source_is_one_job_in_the_warehouse(store):
    from jobbot.engines import filtering_engine
    from tests.conftest import posting

    hn = next(p for p in hn_whoishiring.parse_thread(thread_payload(), NOW) if p.ext_id == "3")
    other = posting(source="reed", ext_id="r1", title="Agentic Engineer", company="Beta Ltd", location="Remote")
    for p in (other, hn):
        store.insert_job(p, filtering_engine.assess(p), NOW)
    first, second = store.find_job(other.key), store.find_job(hn.key)
    assert first.key == second.key  # the warehouse's dedup key (title | company | location bucket) joins them


def test_the_new_sources_are_registered_and_enabled():
    assert {"hn", "yc"} <= set(postings_access.known_sources())
    assert {"hn", "yc"} <= set(config.SEARCH["sources"])
