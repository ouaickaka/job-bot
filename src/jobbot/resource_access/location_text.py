"""ResourceAccess: reading a place out of free text for the sources that do not give one (HN threads, YC listings).

Pure and stdlib only. Two questions: is this place in the UK, and is a "remote" offer open to someone in the UK
("Remote (US only)" is not). The filtering engine then applies the configured locations to what these return.
"""

from __future__ import annotations

import re

UK_PLACES = (
    "uk", "gb", "u.k.", "united kingdom", "great britain", "britain", "england", "scotland", "wales", "northern ireland",
    "london", "manchester", "birmingham", "leeds", "bristol", "cambridge", "oxford", "edinburgh", "glasgow", "reading",
    "milton keynes", "nottingham", "leicester", "sheffield", "liverpool", "newcastle", "belfast", "cardiff", "brighton",
    "wolverhampton", "coventry", "west midlands", "solihull", "telford", "walsall", "dudley", "stafford", "lichfield",
)  # fmt: skip
OPEN_REGIONS = ("europe", "emea", "eu", "eea", "worldwide", "global", "anywhere", "gmt", "bst", "cet", "cest", "any time ?zone")
CLOSED_REGIONS = (
    "us", "usa", "u.s.", "u.s.a.", "united states", "canada", "north america", "americas", "latam", "latin america", "apac",
    "india", "australia", "est", "edt", "cst", "cdt", "pst", "pdt", "mst", "mdt", "et", "pt", "ct", "american time ?zones?",
)  # fmt: skip
US_ONLY = re.compile(
    r"\b(us|usa|u\.s\.a?\.?|united states|canada)[ -]?(only|based|residents?|citizens?|work authori[sz]ation)\b"
    r"|\bonly (in |within )?(the )?(us|usa|united states)\b|\bwithin the (us|usa|united states)\b",
    re.I,
)


def _words(options: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?<![\w.])(" + "|".join(o if "?" in o else re.escape(o) for o in options) + r")(?![\w])", re.I)


UK_RE = _words(UK_PLACES)
OPEN_RE = _words(OPEN_REGIONS)
CLOSED_RE = _words(CLOSED_REGIONS)


def is_uk(text: str) -> bool:
    return UK_RE.search(text or "") is not None


def remote_closed_to_uk(text: str, context: str = "") -> bool:
    """True when a remote offer names only regions without the UK ("Remote (US)", "REMOTE, EST time zone").

    `text` is the remote phrase itself; `context` is the rest of the header, searched for explicit "US only" wording.
    """
    if UK_RE.search(text) or OPEN_RE.search(text):
        return False
    if CLOSED_RE.search(text):
        return True
    return US_ONLY.search(f"{text} {context}") is not None
