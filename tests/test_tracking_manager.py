"""Manager test: tracking use cases with real engines and a fake mailbox. Checks that non-job mail is never processed."""

from pathlib import Path

from jobbot.contracts import Attachment, MailBatch, MailMessage, Pick
from jobbot.managers import tracking_manager
from jobbot.resource_access.job_store import JobStore
from tests.conftest import NOW, job, posting

INVITE = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=Europe/London:20260512T100000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"


class FakeMailbox:
    """Mimics mailbox_access.fetch_recent: attachments are attached only for messages the caller accepts."""

    def __init__(self, messages):
        self.messages = messages  # (MailMessage, [Attachment])

    def fetch_recent(self, days, *, wants_message, wants_attachment):
        out = []
        for message, candidates in self.messages:
            if wants_message(message):
                message.attachments = [a for a in candidates if wants_attachment(a)]
            out.append(message)
        return MailBatch(total=len(self.messages), messages=out)


class FakeDecisions:
    def decide(self, questions, state):
        return {"kind": {"choice": "interview", "confidence": 0.9}, "needs_reply": {"noul": 0.7}}, 0.0

    def extract(self, fields, text):
        raise RuntimeError("extraction unavailable in this test")


def test_only_job_mail_has_its_attachments_saved(store: JobStore, data_dir: Path):
    job_mail = MailMessage(
        msg_id="<invite@acme>", received="2026-05-04T10:00:00", sender="hr@acme.co.uk",
        from_header="HR <hr@acme.co.uk>", subject="Interview for your application",
        body="Thanks for your application. Interview next steps.",
    )  # fmt: skip
    newsletter = MailMessage(
        msg_id="<digest>", received="2026-05-04T11:00:00", sender="news@example.com",
        from_header="News <news@example.com>", subject="Weekly digest", body="marketing newsletter",
    )  # fmt: skip
    mailbox = FakeMailbox(
        [
            (job_mail, [Attachment("invite.ics", "text/calendar", len(INVITE), INVITE)]),
            (newsletter, [Attachment("report.pdf", "application/pdf", 4, b"%PDF")]),
        ]
    )

    tracking_manager.ingest_replies(14, store=store, mailbox=mailbox, decisions=FakeDecisions(), attachments=_real_attachments())

    assert store.has_reply("<invite@acme>")
    assert not store.has_reply("<digest>")
    saved = sorted(p.name for p in (data_dir / "attachments").iterdir())
    assert len(saved) == 1 and saved[0].endswith("invite.ics")  # the newsletter PDF was never written
    stored = store.load_replies()[0]
    assert stored.interview_when == "2026-05-12 10:00 Europe/London"


def test_outcomes_follow_replies_and_a_silent_application_eventually_fails(store: JobStore):
    store.insert_job(posting(ext_id="a", company="Acme Ltd"), _assessment(), NOW)
    store.insert_job(posting(ext_id="b", company="Beta Works", title="Head of AI"), _assessment(), NOW)
    row_a = job(ext_id="a", company="Acme Ltd")
    row_b = job(ext_id="b", company="Beta Works", title="Head of AI")
    store.insert_picks(
        [Pick(0.5, row_a, "best_match", "engineer|senior|board"), Pick(0.4, row_b, "best_match", "head_of|senior|board")],
        "2026-05-01",
    )
    store.mark_applied(("adzuna", "a"), "2026-05-01")
    store.mark_applied(("adzuna", "b"), "2026-05-01")
    store.save_reply(_reply("<r1>", "2026-05-03T09:00:00", "hr@acme.co.uk", "Interview", "interview", company="Acme Ltd"))

    updated = tracking_manager.refresh_outcomes("2026-05-25", store=store)

    assert updated == 2
    outcomes = dict(store.outcomes_by_arm())
    assert sorted(outcomes.values()) == ["failure", "success"]


def _assessment():
    from jobbot.contracts import Assessment

    return Assessment(70, "ok")


def _reply(msg_id, received, sender, subject, kind, company):
    from jobbot.contracts import Reply

    return Reply(msg_id=msg_id, received=received, sender=sender, subject=subject, kind=kind, company=company)


def _real_attachments():
    from jobbot.resource_access import attachment_access

    return attachment_access
