"""Engine tests: job-mail rules, outcome mapping and attachment policy. Pure, offline."""

import pytest

from jobbot.contracts import ApplicationRecord, Attachment, Outcome, Reply, StoredJob
from jobbot.engines import reply_engine as re_
from jobbot.utilities import config


@pytest.mark.parametrize(
    ("sender", "subject", "text", "targets", "expected"),
    [
        ("Greenhouse <no-reply@greenhouse.io>", "Hello", "", set(), True),
        ("Jobs <jobs-noreply@linkedin.com>", "Your application", "interview", set(), False),
        ("hr@acme.co.uk", "Interview for your application", "Thanks for your application. Next steps.", set(), True),
        ("news@example.com", "Weekly digest", "marketing newsletter", set(), False),
        ("hr@acme.co.uk", "Hello", "Acme wants to talk", {"acme"}, False),
        ("someone@example.com", "Update", "Unrelated", set(), False),
    ],
)
def test_is_job_mail(sender, subject, text, targets, expected):
    assert re_.is_job_mail(sender, subject, text, targets) is expected


def test_target_names_read_the_manual_log_and_the_store():
    names = re_.target_names(["Beta Ltd", ""], "| 2026-05-01 | Acme Ltd | Engineer |")
    assert names == {"beta ltd", "acme ltd"}


def app(applied_on="2026-05-01", company="Acme Ltd", outcome=None):
    return ApplicationRecord("adzuna", "1", company, applied_on, outcome)


def reply(kind="interview", received="2026-05-03T09:00:00", company="Acme Ltd", sender="hr@acme.co.uk", subject="Interview"):
    return Reply(msg_id=f"m-{kind}", received=received, sender=sender, subject=subject, kind=kind, company=company)


def test_a_positive_reply_is_a_success():
    assert re_.resolve_outcome(app(), [reply()], "2026-05-10") == Outcome("success", "2026-05-03")


def test_a_rejection_is_a_failure():
    assert re_.resolve_outcome(app(), [reply(kind="rejection")], "2026-05-10") == Outcome("failure", "2026-05-03")


def test_silence_for_longer_than_the_window_is_a_failure():
    assert re_.resolve_outcome(app(), [], "2026-05-25") == Outcome("failure", "2026-05-25")


def test_silence_inside_the_window_leaves_the_application_open():
    assert re_.resolve_outcome(app(), [], "2026-05-10") is None


def test_a_recorded_outcome_is_never_overwritten():
    assert re_.resolve_outcome(app(outcome="success"), [reply(kind="rejection")], "2026-05-25") is None


def test_short_company_names_never_match_replies():
    assert re_.resolve_outcome(app(company="Ab"), [reply(company="Ab")], "2026-05-10") is None


@pytest.mark.parametrize(
    ("filename", "content_type", "size", "accepted"),
    [
        ("cv.pdf", "application/pdf", 100, True),
        ("invite.ics", "text/calendar", 10, True),
        ("spec.docx", re_.DOCX_TYPE, 10, True),
        ("photo.png", "image/png", 10, False),
        ("huge.pdf", "application/pdf", config.MAX_ATTACHMENT_BYTES + 1, False),
    ],
)
def test_only_calendar_pdf_and_docx_under_the_size_limit_are_accepted(filename, content_type, size, accepted):
    assert re_.accept_attachment(Attachment(filename, content_type, size)) is accepted


def test_attachment_role():
    assert re_.attachment_role("interview", "ics", "invite.ics") == "invite"
    assert re_.attachment_role("offer", "pdf", "letter.pdf") == "offer"
    assert re_.attachment_role("recruiter_interest", "pdf", "Offer_letter.pdf") == "offer"
    assert re_.attachment_role("recruiter_interest", "pdf", "role-spec.pdf") == "spec"


def test_a_spec_links_to_a_job_only_with_matching_company_and_title():
    jobs = [StoredJob(source="reed", ext_id="9", title="AI Engineer", company="Acme Ltd")]
    text = "We are hiring an AI Engineer at Acme."
    assert re_.link_spec("Acme", text, jobs) is jobs[0]
    assert re_.link_spec("Other Co", text, jobs) is None
    assert re_.link_spec("Ac", text, jobs) is None
