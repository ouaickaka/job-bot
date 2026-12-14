"""ResourceAccess: the AI provider (OpenRouter).

decide() / decide_many(): Jev typed decisions. extract(): Clairic field extraction from text or from a PDF.
write(): the free-text writer for application answers (a chat model, not Jev).
Changing the model or the data-handling policy touches only this file.

Decision cache (bronze): every answer is stored with its request, keyed by sha256 of the canonical request. An identical
request is answered from bronze without a network call. --refresh-decisions (network policy refresh_decisions) bypasses
the cache. A cache hit costs nothing, so its cost is reported as 0.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from typing import Any

import httpx

from jobbot.resource_access import raw_store
from jobbot.utilities import http
from jobbot.utilities.config import require_secret
from jobbot.utilities.http import Gateway

BASE_URL = "https://openrouter.ai/api/alpha"
SOURCE = "openrouter"
DECISION_MODEL = "typesafe/jev-1.13"
DECISION_PROVIDER = {"data_collection": "deny", "zdr": True}
EXTRACTION_MODEL = "cloudflare/clairic"
EXTRACTION_PROVIDER = {"data_collection": "deny"}
DECISION_COST_FALLBACK = 0.0
DECISION_KIND = "decision"
EXTRACTION_KIND = "extraction"
WRITER_URL = "https://openrouter.ai/api/v1/chat/completions"
WRITER_MODEL = "deepseek/deepseek-v4.1-flash-1017"
WRITER_PROVIDER = {"order": ["cloudflare", "deepinfra"], "allow_fallbacks": False, "data_collection": "deny"}
WRITER_MAX_TOKENS = 900  # room for the answer; thinking is off (WRITER_REASONING), so none of it goes on reasoning
WRITER_TEMPERATURE = 0.3
WRITER_REASONING = {"enabled": False}  # a thinking model otherwise spends the whole budget thinking and returns no text
WRITING_KIND = "writing"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {require_secret('openrouter')}"}


def _decision_body(questions: dict, state: dict) -> dict[str, Any]:
    return {"model": DECISION_MODEL, "provider": DECISION_PROVIDER, "questions": questions, "state": state}


def _cost(body: dict) -> float:
    return body.get("usage", {}).get("cost", DECISION_COST_FALLBACK)


def _cached(kind: str, key: str) -> dict | None:
    """The newest recorded response for this request, or None. Bypassed by --refresh-decisions."""
    if http.policy().refresh_decisions:
        return None
    with raw_store.open_bronze() as bronze:
        found = bronze.latest(kind, key)
        if found is None:
            return None
        return json.loads(raw_store.read(found))["response"]


def _remember(kind: str, key: str, request: dict, response: dict, status: int) -> None:
    """Store the request with its answer. The file is content-addressed, so an identical answer is stored once."""
    payload = raw_store.canonical_json({"request": request, "response": response})
    raw_store.record(kind, SOURCE, payload, ext="json", fetched_at=datetime.now(UTC), status=status, request_key=key)


def decide(questions: dict, state: dict, *, timeout: float = 60, transport: httpx.BaseTransport | None = None):
    """One Jev decision request. Returns (answers, cost in USD); a cache hit returns cost 0."""
    body = _decision_body(questions, state)
    key = raw_store.key_of(DECISION_KIND, SOURCE, body)
    cached = _cached(DECISION_KIND, key)
    if cached is not None:
        return cached["answers"], 0.0
    http.require_network(SOURCE)
    with http.sync_client(transport) as client:
        response = http.request_sync(client, "POST", f"{BASE_URL}/decisions", headers=_headers(), json=body, timeout=timeout)
    response.raise_for_status()
    answer = response.json()
    _remember(DECISION_KIND, key, body, answer, response.status_code)
    return answer["answers"], _cost(answer)


async def decide_many(
    gateway: Gateway, requests: list[tuple[dict, dict]], *, timeout: float = 60
) -> list[tuple[dict, float] | BaseException]:
    """Concurrent Jev decisions, bounded by the 'openrouter' host limit. Failures are returned, not raised.

    A cache hit needs neither the key nor the network, so the secret is read only for a request that is really sent.
    """

    async def one(questions: dict, state: dict) -> tuple[dict, float]:
        body = _decision_body(questions, state)
        key = raw_store.key_of(DECISION_KIND, SOURCE, body)
        cached = _cached(DECISION_KIND, key)
        if cached is not None:
            return cached["answers"], 0.0
        http.require_network(SOURCE)
        response = await gateway.request(
            "POST",
            f"{BASE_URL}/decisions",
            key=SOURCE,
            headers=_headers(),
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        answer = response.json()
        _remember(DECISION_KIND, key, body, answer, response.status_code)
        return answer["answers"], _cost(answer)

    return await asyncio.gather(*(one(q, s) for q, s in requests), return_exceptions=True)


def extract(fields: dict, text: str, *, timeout: float = 60, transport: httpx.BaseTransport | None = None) -> dict:
    """Clairic extraction over plain text. The state must be a plain string.

    List-valued fields need {"type": "list", "items": "text"}; callers in this project only use text fields.
    """
    if not isinstance(text, str):
        raise TypeError("Clairic state must be a plain string")
    body = {"model": EXTRACTION_MODEL, "provider": EXTRACTION_PROVIDER, "fields": fields, "state": text}
    return _extract_cached(body, timeout, transport)


def extract_pdf(fields: dict, pdf_bytes: bytes, *, timeout: float = 90) -> dict:
    """Clairic extraction over a PDF sent as an asset. Used only as a fallback for scanned PDFs.

    The asset shape below follows the brief and has NOT been verified against the live API; any failure is for the
    caller to turn into an empty result.
    """
    body = {
        "model": EXTRACTION_MODEL,
        "provider": EXTRACTION_PROVIDER,
        "fields": fields,
        "state": "The attached PDF is the document to extract from.",
        "assets": [{"type": "pdf", "mime_type": "application/pdf", "data": base64.b64encode(pdf_bytes).decode()}],
    }
    return _extract_cached(body, timeout, None)


def _extract_cached(body: dict, timeout: float, transport: httpx.BaseTransport | None) -> dict:
    key = raw_store.key_of(EXTRACTION_KIND, SOURCE, body)
    cached = _cached(EXTRACTION_KIND, key)
    if cached is not None:
        return cached["answers"]
    http.require_network(SOURCE)
    with http.sync_client(transport) as client:
        response = http.request_sync(client, "POST", f"{BASE_URL}/extractions", headers=_headers(), json=body, timeout=timeout)
    response.raise_for_status()
    answer = response.json()
    _remember(EXTRACTION_KIND, key, body, answer, response.status_code)
    return answer["answers"]


def write(prompt: str, *, timeout: float = 90, transport: httpx.BaseTransport | None = None) -> str:
    """One chat completion for a free-text application answer. Returns the model's text.

    The answer is cached in bronze like a decision: an identical prompt is answered from the recorded response, so a dry run
    and the submit that follows it send the same words. The prompt is recorded in bronze, as every request is.
    """
    body = {
        "model": WRITER_MODEL,
        "provider": WRITER_PROVIDER,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": WRITER_MAX_TOKENS,
        "temperature": WRITER_TEMPERATURE,
        "reasoning": WRITER_REASONING,
    }
    key = raw_store.key_of(WRITING_KIND, SOURCE, body)
    cached = _cached(WRITING_KIND, key)
    if cached is not None:
        return _completion_text(cached)
    http.require_network(SOURCE)
    with http.sync_client(transport) as client:
        response = http.request_sync(client, "POST", WRITER_URL, headers=_headers(), json=body, timeout=timeout)
    response.raise_for_status()
    answer = response.json()
    if _completion_text(answer):  # an empty reply (cut off, refused) is not kept, or every retry would repeat it
        _remember(WRITING_KIND, key, body, answer, response.status_code)
    return _completion_text(answer)


def _completion_text(response: dict) -> str:
    return (response["choices"][0]["message"]["content"] or "").strip()
