"""Data contracts passed between layers.

Plain dataclasses only: no sqlite rows, HTTP responses, parsed HTML or PDF objects cross the ResourceAccess boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SHORTLIST = "shortlist"
FILTERED = "filtered:"
APPLIED = "applied"


class JobBotError(Exception):
    """An expected, reportable failure: missing secret, failed source, render error, bad option."""


class OfflineError(JobBotError):
    """A call that would reach the network was refused by the run's network policy (see utilities/http.Policy)."""


def is_applied(status: str | None) -> bool:
    """Same rule as the old `status like 'applied%'` (case-insensitive prefix)."""
    return (status or "").lower().startswith(APPLIED)


@dataclass
class Posting:
    """A job advert as returned by one source. `key` is (source, ext_id)."""

    source: str
    ext_id: str
    title: str
    company: str
    location: str
    url: str | None
    apply_type: str
    description: str = ""
    posted: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_text: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.ext_id)


@dataclass
class PostingBatch:
    postings: list[Posting]
    failed_sources: list[str]


@dataclass
class Assessment:
    """Output of the filtering engine. `score` is None when the posting is filtered out."""

    score: int | None
    reason: str
    salary_lo: float | None = None
    salary_hi: float | None = None
    needs_location_check: bool = False

    @property
    def status(self) -> str:
        return SHORTLIST if self.score else FILTERED + self.reason


@dataclass
class StoredJob:
    """A job row as the rest of the system sees it (the store converts rows to this)."""

    source: str
    ext_id: str
    title: str = ""
    company: str = ""
    location: str = ""
    url: str | None = None
    apply_type: str = ""
    status: str = ""
    score: int | None = None
    final_score: float | None = None
    description: str = ""
    spec_text: str = ""
    salary_text: str = ""
    screened: bool = False
    jev_location: float | None = None
    jev_seniority: str | None = None
    jev_fit: float | None = None
    jev_redflag: float | None = None
    ats_done: bool = False
    ats_score: int | None = None
    ats_score_tailored: int | None = None
    ats_missing_true: list[str] = field(default_factory=list)
    ats_gaps: list[str] = field(default_factory=list)
    tailored_cv: str | None = None
    salary_lo: float | None = None
    salary_hi: float | None = None
    first_seen: str | None = None
    apply_url: str | None = None  # the employer's own apply address, resolved from an aggregator link (silver)
    apply_status: str = ""  # outcome of the last resolution attempt (see LinkResolution), '' when never tried
    apply_checked: str | None = None  # when that attempt was made (ISO time)

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.ext_id)

    @property
    def route_url(self) -> str | None:
        """The address a route is chosen from and opened at: the resolved apply address when there is one, else `url`."""
        return self.apply_url or self.url


@dataclass
class LinkResolution:
    """What following an aggregator link found. `status` is one of:
    resolved (url is the address the link led to), blocked (a bot challenge or CAPTCHA answered), gone (the advert is
    withdrawn), no_link (the page showed no apply link), error (the network failed). Only resolved carries a url."""

    status: str
    url: str | None = None
    chain: list[str] = field(default_factory=list)  # the addresses visited, in order, for the record
    note: str = ""


@dataclass
class Advert:
    """Full advert text. `url` and `apply_type` are set only when a source reveals an external apply link."""

    description: str
    url: str | None = None
    apply_type: str | None = None


@dataclass
class Screening:
    location_ok: float
    seniority: str
    fit: float
    red_flag: float
    final_score: int
    status: str


@dataclass
class Match:
    base_score: int
    tailored_score: int
    added_terms: list[str]
    gaps: list[str]
    required: list[str]
    nice: list[str]
    pdf_path: str | None


@dataclass
class Pick:
    theta: float
    job: StoredJob
    pool: str
    arm: str


@dataclass
class ApplicationView:
    job: StoredJob
    planned_on: str | None
    applied_on: str | None
    outcome: str | None
    outcome_on: str | None
    pool: str | None
    arm: str | None


@dataclass
class TailoredCv:
    job_key: tuple[str, str]
    markdown: str
    match: Match
    pdf_path: str | None


@dataclass
class ApplicationRecord:
    source: str
    ext_id: str
    company: str
    applied_on: str
    outcome: str | None

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.ext_id)


@dataclass
class Outcome:
    outcome: str
    outcome_on: str


@dataclass
class StoredAttachment:
    """A mail attachment as the silver layer keeps it: the bronze address (sha256 and path) plus the file name."""

    filename: str
    kind: str
    sha256: str
    path: str
    size: int | None = None


@dataclass
class ArmRow:
    arm: str
    applied: int
    positive: int
    posterior: float


@dataclass
class Attachment:
    filename: str
    content_type: str
    size: int
    data: bytes = field(default=b"", repr=False)


@dataclass
class MailMessage:
    msg_id: str
    received: str
    sender: str  # bare address
    from_header: str  # decoded From header
    subject: str
    body: str
    attachments: list[Attachment] = field(default_factory=list)


@dataclass
class MailBatch:
    total: int
    messages: list[MailMessage]


@dataclass
class Reply:
    msg_id: str
    received: str
    sender: str
    subject: str
    kind: str
    confidence: float | None = None
    needs_reply: float | None = None
    company: str | None = None
    role: str | None = None
    salary: str | None = None
    interview_when: str | None = None
    bonus: str | None = None
    notice_period: str | None = None
    start_date: str | None = None
    attachments: list[str] = field(default_factory=list)
    spec_text: str | None = None


# --- the apply step: one application form, read, answered and filled by a route adapter -------------------------

FORM_KINDS = ("text", "textarea", "select", "radio", "checkbox", "file", "number", "date")
ANSWER_SOURCES = ("bank", "jev", "writer", "cv", "default")
RUN_STATUSES = ("filled", "needs_review", "submitted", "manual", "failed")


@dataclass
class FormQuestion:
    """One field of an application form. `id` is unique within the form; `options` is empty for free fields."""

    id: str
    label: str
    kind: str
    options: list[str] = field(default_factory=list)
    required: bool = False

    def __post_init__(self) -> None:
        if self.kind not in FORM_KINDS:
            raise ValueError(f"unknown form kind {self.kind!r}; expected one of {', '.join(FORM_KINDS)}")


@dataclass
class Answer:
    """A value for one question, with where it came from. `confidence` is 1.0 for bank, cv and default answers."""

    question_id: str
    value: str
    source: str
    confidence: float | None = None

    def __post_init__(self) -> None:
        if self.source not in ANSWER_SOURCES:
            raise ValueError(f"unknown answer source {self.source!r}; expected one of {', '.join(ANSWER_SOURCES)}")


@dataclass
class ApplicationRun:
    """One attempt at one application. `status` says how far it got; `error` says why it stopped (never a secret)."""

    job_key: tuple[str, str]
    route: str
    status: str
    questions: list[FormQuestion] = field(default_factory=list)
    answers: list[Answer] = field(default_factory=list)
    unresolved: list[FormQuestion] = field(default_factory=list)
    cv_path: str | None = None
    screenshots: list[str] = field(default_factory=list)
    evidence: dict[str, Any] | None = None
    error: str | None = None
    submit_located: bool | None = None  # set only by a route check: the adapter found the submit button
    not_filled: list[str] = field(default_factory=list)  # labels of answers the form would not take; the run needs a person

    def __post_init__(self) -> None:
        if self.status not in RUN_STATUSES:
            raise ValueError(f"unknown run status {self.status!r}; expected one of {', '.join(RUN_STATUSES)}")
