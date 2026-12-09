"""ResourceAccess: the AI provider (OpenRouter).

decide() / decide_many(): Jev typed decisions. extract(): Clairic field extraction from text or from a PDF.
Changing the model or the data-handling policy touches only this file.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx

from jobbot.utilities import http
from jobbot.utilities.config import require_secret
from jobbot.utilities.http import Gateway

BASE_URL = "https://openrouter.ai/api/alpha"
DECISION_MODEL = "typesafe/jev-1.13"
DECISION_PROVIDER = {"data_collection": "deny", "zdr": True}
EXTRACTION_MODEL = "cloudflare/clairic"
EXTRACTION_PROVIDER = {"data_collection": "deny"}
DECISION_COST_FALLBACK = 0.0


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {require_secret('openrouter')}"}


def _decision_body(questions: dict, state: dict) -> dict[str, Any]:
    return {"model": DECISION_MODEL, "provider": DECISION_PROVIDER, "questions": questions, "state": state}


def _decision_result(body: dict) -> tuple[dict, float]:
    return body["answers"], body.get("usage", {}).get("cost", DECISION_COST_FALLBACK)


def decide(questions: dict, state: dict, *, timeout: float = 60, transport: httpx.BaseTransport | None = None):
    """One Jev decision request. Returns (answers, cost in USD)."""
    with http.sync_client(transport) as client:
        response = http.request_sync(
            client, "POST", f"{BASE_URL}/decisions", headers=_headers(), json=_decision_body(questions, state), timeout=timeout
        )
    response.raise_for_status()
    return _decision_result(response.json())


async def decide_many(
    gateway: Gateway, requests: list[tuple[dict, dict]], *, timeout: float = 60
) -> list[tuple[dict, float] | BaseException]:
    """Concurrent Jev decisions, bounded by the 'openrouter' host limit. Failures are returned, not raised."""
    headers = _headers()

    async def one(questions: dict, state: dict) -> tuple[dict, float]:
        response = await gateway.request(
            "POST",
            f"{BASE_URL}/decisions",
            key="openrouter",
            headers=headers,
            json=_decision_body(questions, state),
            timeout=timeout,
        )
        response.raise_for_status()
        return _decision_result(response.json())

    return await asyncio.gather(*(one(q, s) for q, s in requests), return_exceptions=True)


def extract(fields: dict, text: str, *, timeout: float = 60) -> dict:
    """Clairic extraction over plain text. The state must be a plain string.

    List-valued fields need {"type": "list", "items": "text"}; callers in this project only use text fields.
    """
    if not isinstance(text, str):
        raise TypeError("Clairic state must be a plain string")
    body = {"model": EXTRACTION_MODEL, "provider": EXTRACTION_PROVIDER, "fields": fields, "state": text}
    with http.sync_client() as client:
        response = http.request_sync(client, "POST", f"{BASE_URL}/extractions", headers=_headers(), json=body, timeout=timeout)
    response.raise_for_status()
    return response.json()["answers"]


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
    with http.sync_client() as client:
        response = http.request_sync(client, "POST", f"{BASE_URL}/extractions", headers=_headers(), json=body, timeout=timeout)
    response.raise_for_status()
    return response.json()["answers"]
