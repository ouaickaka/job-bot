"""Bronze, the raw layer: content addressing, the decision cache and the network policy. Offline (mocked HTTP)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from jobbot.contracts import OfflineError
from jobbot.resource_access import decision_access, postings_access, raw_store
from jobbot.utilities import config, http
from tests.conftest import NOW


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.gz"))


def test_identical_payloads_are_stored_once_and_read_back_exactly(data_dir):
    first = raw_store.record("posting", "reed", b'{"results": []}', ext="json", fetched_at=NOW, query={"keyword": "ai"}, status=200)
    again = raw_store.record("posting", "reed", b'{"results": []}', ext="json", fetched_at=NOW, query={"keyword": "ai"}, status=200)
    later = raw_store.record(
        "posting", "reed", b'{"results": []}', ext="json", fetched_at=NOW + timedelta(days=3), query={"keyword": "ai"}, status=200
    )
    other_query = raw_store.record("posting", "reed", b'{"results": []}', ext="json", fetched_at=NOW, query={"keyword": "llm"})

    assert first.id == again.id == later.id  # same payload, same request: one manifest row
    assert other_query.id != first.id  # same bytes answering another request: a second row ...
    assert len(_files(data_dir / "bronze")) == 1  # ... but still one file
    assert first.path == f"posting/reed/2026-05-10/{first.sha256}.json.gz"
    assert raw_store.read(first) == b'{"results": []}'
    assert raw_store.records("posting")[0].query == {"keyword": "ai"}


def test_bronze_refuses_unknown_kinds(data_dir):
    with pytest.raises(ValueError, match="unknown bronze kind"):
        raw_store.record("guess", "x", b"y", ext="txt")


def test_bronze_files_are_gzip_with_no_timestamp_so_the_bytes_are_reproducible(data_dir):
    one = raw_store.record("advert", "reed", b"<p>same</p>", ext="html", fetched_at=NOW, query={"ext_id": "5"})
    two = raw_store.record("advert", "reed", b"<p>same</p>", ext="html", fetched_at=NOW + timedelta(days=1), query={"ext_id": "6"})
    assert one.sha256 == two.sha256 and one.path == two.path
    assert one.file.read_bytes()[4:8] == b"\x00\x00\x00\x00"  # gzip MTIME field is zero


QUESTIONS = {"fit": {"type": "score", "instructions": "How well?", "criteria": ["poor", "good"]}}


STATE = {"candidate": "Kaka", "job_title": "AI Engineer", "advert": "Python and LLM agents."}


def test_an_identical_decision_request_is_answered_from_bronze_without_a_network_call(secrets):
    secrets("openrouter", "OR-KEY\n")
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": {"fit": {"score": 3}}, "usage": {"cost": 0.00002}})

    transport = httpx.MockTransport(handler)
    answers, cost = decision_access.decide(QUESTIONS, STATE, transport=transport)
    assert answers == {"fit": {"score": 3}} and cost == pytest.approx(0.00002) and len(calls) == 1

    answers_again, cost_again = decision_access.decide(QUESTIONS, STATE, transport=transport)
    assert answers_again == answers and cost_again == 0.0
    assert len(calls) == 1  # the second request never reached the provider

    changed = dict(STATE, advert="A different advert.")  # any change to the request is a new cache key
    decision_access.decide(QUESTIONS, changed, transport=transport)
    assert len(calls) == 2


def test_batch_decisions_use_the_cache_too(secrets):
    secrets("openrouter", "OR-KEY\n")
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": {"fit": {"score": 2}}})

    requests = [(QUESTIONS, STATE)]
    first = http.run(lambda gw: decision_access.decide_many(gw, requests), transport=httpx.MockTransport(handler))
    second = http.run(lambda gw: decision_access.decide_many(gw, requests), transport=httpx.MockTransport(handler))
    assert first == second and len(calls) == 1


def test_a_cache_hit_needs_no_secret_and_an_offline_miss_says_so(secrets, monkeypatch):
    secrets("openrouter", "OR-KEY\n")
    requests = [(QUESTIONS, STATE)]
    handler = lambda request: httpx.Response(200, json={"answers": {"fit": {"score": 1}}})  # noqa: E731
    http.run(lambda gw: decision_access.decide_many(gw, requests), transport=httpx.MockTransport(handler))

    monkeypatch.setattr(config, "SECRETS_DIR", config.SECRETS_DIR.parent / "empty")  # the key is gone from this machine
    replayed = http.run(lambda gw: decision_access.decide_many(gw, requests))
    assert replayed == [({"fit": {"score": 1}}, 0.0)]  # served from bronze, no key read, no network

    with http.use_policy(http.Policy(offline=True)):
        miss = http.run(lambda gw: decision_access.decide_many(gw, [(QUESTIONS, dict(STATE, advert="new"))]))
    assert isinstance(miss[0], OfflineError)  # reported as 'not in bronze', not as a missing secret


def test_refresh_decisions_bypasses_the_cache(secrets):
    secrets("openrouter", "OR-KEY\n")
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"answers": {"fit": {"score": 2}}})

    transport = httpx.MockTransport(handler)
    decision_access.decide(QUESTIONS, STATE, transport=transport)
    with http.use_policy(http.Policy(refresh_decisions=True)):
        decision_access.decide(QUESTIONS, STATE, transport=transport)
    assert len(calls) == 2


def test_an_offline_run_refuses_a_decision_that_is_not_in_bronze(secrets):
    secrets("openrouter", "OR-KEY\n")

    def handler(request):
        raise AssertionError("an offline run must not call the provider")

    with http.use_policy(http.Policy(offline=True)):
        with pytest.raises(OfflineError):
            decision_access.decide(QUESTIONS, STATE, transport=httpx.MockTransport(handler))


def test_a_search_response_is_recorded_before_it_is_parsed_and_never_with_its_key(secrets):
    secrets("reed", "RKEY-SECRET\n")

    def handler(request):
        return httpx.Response(200, json={"results": []})

    http.run(lambda gw: postings_access.adapters()["reed"].fetch(gw, NOW), transport=httpx.MockTransport(handler))
    records = raw_store.records("posting")
    assert records and all(r.source == "reed" and r.status == 200 for r in records)
    for record in records:
        assert b"RKEY-SECRET" not in raw_store.read(record)
        assert "RKEY-SECRET" not in json.dumps(record.query)
