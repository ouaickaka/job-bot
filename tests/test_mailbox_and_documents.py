"""Resource tests: read-only mailbox, CV rendering and the layer-level text checks. Offline.

The CV render test needs Pango (for WeasyPrint) and the personal base CV; it skips itself when either is missing.
"""

from email.message import EmailMessage
from pathlib import Path

import pytest

from jobbot.resource_access import document_access, mailbox_access
from jobbot.utilities import config

INVITE = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:20260512T100000Z\r\nSUMMARY:Call\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"


def raw_message(sender, subject, body, attachment=None):
    message = EmailMessage()
    message["Message-ID"] = f"<{subject.replace(' ', '-')}@test>"
    message["From"] = sender
    message["Subject"] = subject
    message["Date"] = "Mon, 04 May 2026 10:00:00 +0000"
    message.set_content(body)
    if attachment:
        name, content_type, data = attachment
        maintype, subtype = content_type.split("/")
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return message.as_bytes()


class FakeIMAP:
    """Records every call so the test can check the mailbox was only ever read."""

    last = None

    def __init__(self, host, port):
        self.calls = []
        self.logged_out = False
        self.messages = {
            b"1": raw_message(
                "HR <hr@acme.co.uk>",
                "Interview for your application",
                "Thanks for your application.",
                ("invite.ics", "text/calendar", INVITE),
            ),
            b"2": raw_message("news@example.com", "Weekly digest", "newsletter", ("report.pdf", "application/pdf", b"%PDF")),
        }
        FakeIMAP.last = self

    def login(self, user, password):
        self.calls.append(("login", user))

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", mailbox, readonly))

    def search(self, charset, *criteria):
        return "OK", [b"1 2"]

    def fetch(self, number, spec):
        self.calls.append(("fetch", number, spec))
        return "OK", [(b"1 (BODY[] {n})", self.messages[number])]

    def logout(self):
        self.logged_out = True


def test_mail_is_read_only_and_attachments_only_for_wanted_messages(secrets, monkeypatch):
    secrets("icloud", "app-password\n")
    monkeypatch.setattr(mailbox_access.imaplib, "IMAP4_SSL", FakeIMAP)

    batch = mailbox_access.fetch_recent(
        7,
        wants_message=lambda m: "interview" in m.subject.lower(),
        wants_attachment=lambda a: a.filename.endswith(".ics"),
    )

    connection = FakeIMAP.last
    assert ("select", "INBOX", True) in connection.calls  # read-only select
    assert all(call[2] == "(BODY.PEEK[])" for call in connection.calls if call[0] == "fetch")  # never marks as read
    assert connection.logged_out
    job_mail, newsletter = batch.messages
    assert [a.filename for a in job_mail.attachments] == ["invite.ics"]
    assert job_mail.attachments[0].data.startswith(b"BEGIN:VCALENDAR")
    assert newsletter.attachments == []  # the PDF of a non-job message is never decoded into the result


def test_cv_markdown_becomes_html_with_real_tables():
    html = document_access.to_html("| a | b |\n|---|---|\n| 1 | 2 |")
    assert "<table>" in html and "<td>1</td>" in html


def test_pdf_names_are_slugged_per_company_and_role(data_dir):
    path = document_access.pdf_path_for("Acme & Co", "AI Engineer")
    assert path.name == "Kaka_Patel_CV_Acme_Co_AI_Engineer.pdf"
    assert path.parent == data_dir / "cvs"


def _weasyprint_ready() -> bool:
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


@pytest.mark.skipif(
    not _weasyprint_ready(),
    reason="WeasyPrint needs Pango: brew install pango and set DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib (macOS), or apt libpango-1.0-0",
)
@pytest.mark.skipif(not config.CV_MARKDOWN.exists(), reason="the personal base CV is not present")
def test_the_base_cv_renders_to_two_pages_with_clean_extractable_text(tmp_path: Path):
    pdf = tmp_path / "cv.pdf"
    pages = document_access.render_pdf(config.CV_MARKDOWN.read_text(), pdf)
    assert pages == 2
    text = document_access.extract_text(pdf)
    assert "Administrative Officer" in text
    assert not any(ligature in text for ligature in "\ufb00\ufb01\ufb02\ufb03\ufb04")  # ATS-clean: no ligature glyphs
