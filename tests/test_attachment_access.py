"""Resource tests: attachment parsing and storage. Offline: real python-docx and stdlib, temp files only."""

import io

import docx

from jobbot.contracts import Attachment
from jobbot.resource_access import attachment_access as aa

ICS = (
    b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
    b"DTSTART;TZID=Europe/London:20260512T100000\r\n"
    b"DTEND;TZID=Europe/London:20260512T103000\r\n"
    b"SUMMARY:Interview with Acme\r\n  Ltd\r\n"
    b"LOCATION:Teams\\, online\r\n"
    b"ORGANIZER;CN=Jane Doe:mailto:jane@acme.co.uk\r\n"
    b"URL:https://example.test/meet\r\n"
    b"END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_folded_lines_and_tzid_are_read():
    event = aa.parse_ics(ICS)
    assert event.start == "2026-05-12 10:00 Europe/London"
    assert event.end == "2026-05-12 10:30 Europe/London"
    assert event.summary == "Interview with Acme Ltd"  # the continuation line joins without its leading space
    assert event.location == "Teams, online"
    assert event.organizer == "Jane Doe <jane@acme.co.uk>"
    assert event.url == "https://example.test/meet"


def test_utc_and_all_day_starts():
    utc = aa.parse_ics(b"BEGIN:VEVENT\r\nDTSTART:20260512T090000Z\r\nEND:VEVENT\r\n")
    all_day = aa.parse_ics(b"BEGIN:VEVENT\r\nDTSTART;VALUE=DATE:20260512\r\nEND:VEVENT\r\n")
    assert utc.start == "2026-05-12 09:00 UTC"
    assert all_day.start == "2026-05-12"


def test_only_the_first_event_is_read():
    data = b"BEGIN:VEVENT\r\nSUMMARY:first\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nSUMMARY:second\r\nEND:VEVENT\r\n"
    assert aa.parse_ics(data).summary == "first"


def test_docx_text_is_extracted():
    document = docx.Document()
    document.add_paragraph("Role: AI Engineer")
    document.add_paragraph("Salary: £70,000")
    buffer = io.BytesIO()
    document.save(buffer)
    text = aa.text_of("docx", buffer.getvalue())
    assert "Role: AI Engineer" in text and "Salary: £70,000" in text


def test_a_broken_pdf_gives_empty_text_instead_of_an_error():
    assert aa.text_of("pdf", b"not a pdf") == ""


def test_saved_names_are_sanitised_and_never_overwritten(data_dir):
    first = aa.save(Attachment("Offer letter.pdf", "application/pdf", 4, b"%PDF"), "2026-05-04T10:00:00", "hr@acme.co.uk")
    second = aa.save(Attachment("Offer letter.pdf", "application/pdf", 4, b"%PDF"), "2026-05-04T10:00:00", "hr@acme.co.uk")
    assert first.name == "2026-05-04_hr@acme.co.uk_Offer_letter.pdf"
    assert second != first and second.exists()
    assert first.parent == data_dir / "attachments"
