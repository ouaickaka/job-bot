"""Engine: job-mail rules, reply classification policy, attachment policy and outcome mapping. Pure: no I/O.

Mail is read-only upstream. This engine only decides what counts as job mail, which attachments are wanted, how a
reply maps to an application outcome, and what to ask the AI provider.
"""

from __future__ import annotations

import re
from datetime import date

from jobbot.contracts import ApplicationRecord, Attachment, MailMessage, Outcome, Reply, StoredJob
from jobbot.utilities import config

NO_REPLY_DAYS = 21
POSITIVE_KINDS = ("recruiter_interest", "interview", "assessment", "offer")
EXTRACT_KINDS = ("recruiter_interest", "interview", "offer", "assessment")
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ATS_SENDERS = (
    "greenhouse", "lever.co", "ashbyhq", "workable", "smartrecruiters", "teamtailor", "recruitee", "workday", "icims",
    "bamboohr", "linkedin.com", "reed.co.uk", "adzuna", "jooble", "indeed", "hays", "harnham", "oliverbernard", "dgh",
    "bigred", "socium",
)  # fmt: skip
JOB_WORDS = re.compile(
    r"\b(your application|application (for|to|received|update)|applied|your cv|interview|recruiter|recruitment|vacancy|"
    r"candidate|hiring|job offer|offer of employment|assessment|shortlist|unsuccessful|regret to|next steps|"
    r"thank you for applying|salary|notice period|the role|this role|opportunity)\b",
    re.I,
)
SKIP_SENDERS = re.compile(
    r"(jobs-noreply@linkedin|security-noreply@linkedin|messages-noreply@linkedin|jobalerts|job-alerts|newsletter|digest|"
    r"marketing|promo|no-?reply@(adzuna|jooble)|uber|deliveroo|amazon|apple\.com|paypal|bank)",
    re.I,
)
MANUAL_LOG_CELL = re.compile(r"\|\s*\S[^|]*\|\s*([^|]+?)\s*\|")
GENERIC_HEADERS = {"company", "date"}
MIN_COMPANY_LENGTH = 3  # company names this short match too much of the mailbox to trust
SPEC_ROLE_KINDS = ("spec", "offer")

CLASSIFICATION_QUESTIONS: dict = {
    "kind": {
        "type": "choice",
        "instructions": "What is this email about Kaka's job search?",
        "criteria": {
            "received": "Automatic confirmation that an application was received",
            "recruiter_interest": "A recruiter or company wants to talk, asks for a call, or asks for details",
            "interview": "An interview, call or meeting is being arranged or confirmed",
            "assessment": "A test, task or assessment to complete",
            "rejection": "The application was unsuccessful or the role is closed",
            "offer": "A job offer or offer discussion",
            "not_job": "Not about Kaka's own job applications (marketing, alerts, newsletters, unrelated)",
        },
    },
    "needs_reply": {
        "type": "noul",
        "instructions": "Does this email need Kaka to reply or take action?",
        "criteria": {"true": "Asks a question, requests availability, documents or a reply", "false": "Informational only"},
    },
}

EXTRACTION_FIELDS: dict = {
    "company": {"type": "text", "instructions": "The hiring company or recruitment agency"},
    "role": {"type": "text", "instructions": "The job title being discussed"},
    "salary": {"type": "text", "instructions": "Any salary, day rate or pay range mentioned, exactly as written"},
    "when": {"type": "text", "instructions": "Any proposed or confirmed interview/call date and time, exactly as written"},
}
OFFER_FIELDS: dict = {
    "salary": {"type": "text", "instructions": "Base salary or day rate in the offer, exactly as written"},
    "bonus": {"type": "text", "instructions": "Any bonus, commission or equity, exactly as written, or empty"},
    "notice_period": {"type": "text", "instructions": "Notice period required, exactly as written"},
    "start_date": {"type": "text", "instructions": "Proposed start date, exactly as written"},
}


def target_names(applied_companies: list[str], manual_log: str | None) -> set[str]:
    """Lowercase company names Kaka has applied to: from the job store and from the hand-kept log."""
    names = {re.sub(r"[^a-z0-9 ]", "", c.lower()).strip() for c in applied_companies if c}
    if manual_log:
        names |= {re.sub(r"[^a-z0-9 ]", "", m).strip() for m in MANUAL_LOG_CELL.findall(manual_log.lower())}
    return {n for n in names if len(n) > 2 and n not in GENERIC_HEADERS}


def is_job_mail(sender_header: str, subject: str, text: str, targets: set[str]) -> bool:
    address = sender_header.lower()
    if SKIP_SENDERS.search(address):
        return False  # job alert digests: discovery already covers these
    haystack = (address + " " + subject + " " + text[:1500]).lower()
    if any(s in address for s in ATS_SENDERS):
        return True
    if any(t in haystack for t in targets):
        return bool(JOB_WORDS.search(subject + " " + text[:1500]))
    return bool(JOB_WORDS.search(subject)) and bool(JOB_WORDS.search(text[:1500]))


def resolve_outcome(app: ApplicationRecord, replies: list[Reply], today: str) -> Outcome | None:
    """Outcome for an application from the replies, or a failure after NO_REPLY_DAYS of silence. None = still open."""
    if app.outcome:
        return None
    company = re.sub(r"[^a-z0-9]", "", app.company.lower())
    hit = next(
        (
            r
            for r in replies
            if company
            and len(company) > MIN_COMPANY_LENGTH
            and company in re.sub(r"[^a-z0-9]", "", f"{r.company} {r.sender} {r.subject}".lower())
            and r.received[:10] >= app.applied_on
        ),
        None,
    )
    if hit and hit.kind in (*POSITIVE_KINDS, "rejection"):
        return Outcome("success" if hit.kind in POSITIVE_KINDS else "failure", hit.received[:10])
    elapsed = (date.fromisoformat(today) - date.fromisoformat(app.applied_on)).days
    if elapsed > NO_REPLY_DAYS:
        return Outcome("failure", today)
    return None


def linked_to_application(reply: Reply, applications: list[ApplicationRecord]) -> bool:
    """Whether a reply belongs to an application: the applied company is named in it, on or after the applied date.

    Retention (prune) keeps the raw mail of linked replies; the matching is the same as resolve_outcome's.
    """
    haystack = re.sub(r"[^a-z0-9]", "", f"{reply.company or ''} {reply.sender} {reply.subject}".lower())
    for app in applications:
        company = re.sub(r"[^a-z0-9]", "", app.company.lower())
        if company and len(company) > MIN_COMPANY_LENGTH and company in haystack and reply.received[:10] >= app.applied_on:
            return True
    return False


def classification_state(message: MailMessage, attachment_notes: list[str]) -> dict:
    email = message.body[:4000]
    if attachment_notes:
        email += "\n\nAttachments:\n" + "\n".join(attachment_notes)[:1500]
    return {"from": message.from_header, "subject": message.subject, "email": email}


def read_classification(answers: dict) -> tuple[str, float, float]:
    return answers["kind"]["choice"], answers["kind"]["confidence"], answers["needs_reply"]["noul"]


def attachment_kind(filename: str | None, content_type: str | None) -> str | None:
    """'ics', 'pdf', 'docx', or None for anything this project does not read."""
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    if name.endswith(".ics") or ctype == "text/calendar":
        return "ics"
    if name.endswith(".pdf") or ctype == "application/pdf":
        return "pdf"
    if name.endswith(".docx") or ctype == DOCX_TYPE:
        return "docx"
    return None


def accept_attachment(attachment: Attachment) -> bool:
    return attachment_kind(attachment.filename, attachment.content_type) is not None and (attachment.size <= config.MAX_ATTACHMENT_BYTES)


def attachment_role(reply_kind: str, kind: str, filename: str) -> str:
    """'invite' for calendar files, 'offer' for offer or contract documents, otherwise a job 'spec'."""
    if kind == "ics":
        return "invite"
    if reply_kind == "offer" or re.search(r"offer|contract", filename, re.I):
        return "offer"
    return "spec"


def ics_when(start: str | None, end: str | None) -> str | None:
    if not start:
        return None
    return f"{start} – {end}" if end else start


def link_spec(company: str, spec_text: str, jobs: list[StoredJob]) -> StoredJob | None:
    """The stored job a recruiter's spec belongs to: same company (either name contains the other) and title in the spec."""
    wanted = re.sub(r"[^a-z0-9]", "", company.lower())
    if len(wanted) <= MIN_COMPANY_LENGTH:
        return None
    text = spec_text.lower()
    for job in jobs:
        theirs = re.sub(r"[^a-z0-9]", "", job.company.lower())
        if not theirs or not (wanted in theirs or theirs in wanted):
            continue
        if job.title and job.title.lower() in text:
            return job
    return None
