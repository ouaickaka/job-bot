"""Engine: what may leave the server. Scrubs contact details, strips markup and bounds text. Pure: no I/O.

Adverts and emails are third-party text. Everything returned to an AI host passes through here first.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

from jobbot.contracts import JobBotError
from jobbot.utilities import config

REDACTED = "[redacted]"
PROBLEM_SUMMARY_CHARS = 200
PROBLEM_DETAILS_CHARS = 2000
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+44[\s(]*0?|\b0)7\d{3}[\s-]?\d{3}[\s-]?\d{3}\b|\+44[\s(]*\d{2,4}\)?[\s-]?\d{3}[\s-]?\d{3,4}\b")
SCRIPT_OR_STYLE = re.compile(r"(?is)<(script|style)\b.*?</\1>")
TAG = re.compile(r"<[^>]+>")
SPACE = re.compile(r"\s+")


def redact(text: str | None) -> str:
    """Replace email addresses and phone numbers, including the owner's own, with a placeholder."""
    if not text:
        return ""
    out = EMAIL.sub(REDACTED, text)
    out = PHONE.sub(REDACTED, out)
    for secret in (config.OWNER_EMAIL, config.OWNER_PHONE):
        out = out.replace(secret, REDACTED)
    return out


def clean_text(text: str | None, limit: int) -> tuple[str, bool]:
    """Plain text: no scripts, tags or entities; contacts redacted; at most `limit` characters.

    Returns (text, truncated). Truncation is reported so the caller can say so.
    """
    plain = SCRIPT_OR_STYLE.sub(" ", text or "")
    plain = html.unescape(TAG.sub(" ", plain))
    plain = redact(SPACE.sub(" ", plain).strip())
    if len(plain) > limit:
        return plain[:limit].rstrip(), True
    return plain, False


def scrub(value: Any) -> Any:
    """Recursively redact every string in a result (dicts and lists included)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items()}
    return value


def problem_entry(summary: str | None, details: str | None, at: datetime) -> dict[str, str]:
    """One problem-log line: contacts redacted, sizes capped. Raises JobBotError when the summary is empty."""
    text = (summary or "").strip()
    if not text:
        raise JobBotError("summary is empty; say what went wrong in one sentence, for example 'reed returned 429 twice'")
    return {
        "at": at.isoformat(timespec="seconds"),
        "summary": redact(text)[:PROBLEM_SUMMARY_CHARS],
        "details": redact((details or "").strip())[:PROBLEM_DETAILS_CHARS],
    }
