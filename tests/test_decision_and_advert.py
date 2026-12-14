"""Resource tests: AI provider and advert access, against mocked HTTP. Offline."""

import json

import httpx
import pytest

from jobbot.contracts import StoredJob
from jobbot.resource_access import advert_access, decision_access
from jobbot.utilities import http
from tests.conftest import job


def test_decide_sends_the_data_policy_and_returns_the_cost(secrets):
    secrets("openrouter", "OR-KEY\n")
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answers": {"fit": {"score": 3}}, "usage": {"cost": 0.00003}})

    answers, cost = decision_access.decide({"q": {}}, {"candidate": "x"}, transport=httpx.MockTransport(handler))
    assert answers == {"fit": {"score": 3}}
    assert cost == pytest.approx(0.00003)
    assert seen["auth"] == "Bearer OR-KEY"
    assert seen["body"]["model"] == "typesafe/jev-1.13"
    assert seen["body"]["provider"] == {"data_collection": "deny", "zdr": True}


def test_decide_many_returns_a_failed_call_as_a_value(secrets):
    secrets("openrouter", "OR-KEY\n")

    def handler(request):
        if json.loads(request.content)["state"]["job_title"] == "bad":
            return httpx.Response(500)
        return httpx.Response(200, json={"answers": {}})

    requests = [({}, {"job_title": "good"}), ({}, {"job_title": "bad"})]
    results = http.run(lambda gw: decision_access.decide_many(gw, requests), transport=httpx.MockTransport(handler))
    assert isinstance(results[0], tuple)
    assert isinstance(results[1], httpx.HTTPStatusError)


def test_extraction_refuses_a_structured_state(secrets):
    secrets("openrouter", "OR-KEY\n")
    with pytest.raises(TypeError, match="plain string"):
        decision_access.extract({}, {"not": "a string"})  # type: ignore[arg-type]


def test_reed_adverts_route_to_the_external_apply_page(secrets):
    secrets("reed", "RKEY\n")
    stored: StoredJob = job(source="reed", ext_id="5", description="short", url="https://reed/5", apply_type="external")

    def handler(request):
        return httpx.Response(
            200,
            json={
                "jobDescription": "<p>Full advert with plenty of detail about the role and the team.</p>",
                "externalUrl": "https://boards.greenhouse.io/acme/jobs/9",
                "jobUrl": "https://reed/5",
            },
        )

    advert = http.run(lambda gw: advert_access.fetch_advert(gw, stored), transport=httpx.MockTransport(handler))
    assert advert.url == "https://boards.greenhouse.io/acme/jobs/9"
    assert advert.apply_type == "greenhouse"
    assert advert.description.startswith("Full advert")


def test_a_long_description_is_not_refetched():
    stored = job(source="reed", ext_id="5", description="x" * 1500)

    def handler(request):
        raise AssertionError("no request expected for a long description")

    advert = http.run(lambda gw: advert_access.fetch_advert(gw, stored), transport=httpx.MockTransport(handler))
    assert advert.description == "x" * 1500 and advert.apply_type is None


def test_write_sends_the_writer_model_and_the_data_policy_and_returns_the_text(secrets, data_dir):
    secrets("openrouter", "OR-KEY\n")
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "<answer>I led a team of four.</answer>"}}]})

    text = decision_access.write("Write the answer.", transport=httpx.MockTransport(handler))
    assert text == "<answer>I led a team of four.</answer>"
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["body"]["model"] == "deepseek/deepseek-v4.1-flash-1017"
    assert seen["body"]["provider"] == {"order": ["cloudflare", "deepinfra"], "allow_fallbacks": False, "data_collection": "deny"}
    assert seen["body"]["max_tokens"] == 900 and seen["body"]["temperature"] == 0.3
    assert seen["body"]["reasoning"] == {"enabled": False}  # thinking would spend the budget and return no text
    assert seen["body"]["messages"] == [{"role": "user", "content": "Write the answer."}]


def test_an_identical_writer_prompt_is_answered_from_bronze_without_a_call(secrets, data_dir):
    secrets("openrouter", "OR-KEY\n")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "<answer>Once.</answer>"}}]})

    first = decision_access.write("Same prompt.", transport=httpx.MockTransport(handler))
    again = decision_access.write("Same prompt.", transport=httpx.MockTransport(handler))
    assert first == again == "<answer>Once.</answer>"
    assert len(calls) == 1  # the second answer came from the recorded response


def test_a_writer_call_is_refused_when_the_run_is_offline(secrets, data_dir):
    from jobbot.contracts import OfflineError

    secrets("openrouter", "OR-KEY\n")
    with http.use_policy(http.Policy(offline=True)), pytest.raises(OfflineError):
        decision_access.write("Not recorded yet.", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
