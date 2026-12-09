"""ResourceAccess: attachment storage and text extraction.

.docx via python-docx, .pdf via pypdfium2 (PDFium, local), with a Clairic asset fallback for scanned PDFs, and .ics via a
small stdlib parser (RFC 5545 folding, TZID and escapes). Nothing here decides whether an attachment is wanted.

archive() keeps the bytes in bronze (content-addressed, so an attachment sent twice is stored once). save() also writes a
readable copy under data/attachments/, as it always has.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pypdfium2 as pdfium

from jobbot.contracts import Attachment
from jobbot.resource_access import decision_access, raw_store
from jobbot.utilities import config


@dataclass(frozen=True)
class IcsEvent:
    start: str | None
    end: str | None
    summary: str
    location: str
    organizer: str
    url: str


def archive(attachment: Attachment) -> raw_store.RawRecord:
    """Keep the original bytes in bronze. Returns the record (its sha256 and path go into the silver attachment row)."""
    ext = re.sub(r"[^a-z0-9]", "", (attachment.filename.rsplit(".", 1)[-1] if "." in attachment.filename else "").lower())[:8]
    return raw_store.record(
        "attachment",
        "icloud",
        attachment.data,
        ext=ext or "bin",
        query={"filename": attachment.filename, "content_type": attachment.content_type},
    )


def save(attachment: Attachment, received: str, sender: str) -> Path:
    """Write an attachment to data/attachments/<date>_<sender>_<filename>. Name clashes get a numeric suffix."""
    date = (received or "")[:10] or "undated"
    safe_sender = re.sub(r"[^A-Za-z0-9._@-]+", "_", sender)[:60] or "unknown"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", attachment.filename)[:120] or "attachment"
    config.ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.ATTACHMENTS_DIR / f"{date}_{safe_sender}_{safe_name}"
    counter = 2
    while path.exists():
        path = config.ATTACHMENTS_DIR / f"{date}_{safe_sender}_{counter}_{safe_name}"
        counter += 1
    path.write_bytes(attachment.data)
    return path


def text_of(kind: str, data: bytes) -> str:
    """Plain text of a docx or pdf. Empty string when nothing can be read (never raises for bad files)."""
    if kind == "docx":
        return _docx_text(data)
    if kind == "pdf":
        return _pdf_text(data)
    return ""


def _docx_text(data: bytes) -> str:
    import docx  # python-docx, imported lazily

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception:
        return ""
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(part for part in parts if part.strip())


def _pdf_text(data: bytes) -> str:
    try:
        document = pdfium.PdfDocument(data)
    except Exception:
        return ""
    try:
        text = "\n".join(document[i].get_textpage().get_text_range() for i in range(len(document)))
    finally:
        document.close()
    if text.strip():
        return text
    try:  # scanned PDF: no text layer, so ask the AI provider (fallback only; result may be empty)
        answers = decision_access.extract_pdf({"text": {"type": "text", "instructions": "All text in the document"}}, data)
        return str((answers.get("text") or {}).get("value") or "")
    except Exception:
        return ""


def parse_ics(data: bytes) -> IcsEvent:
    """First VEVENT in an iCalendar file."""
    lines = _unfold(data.decode("utf-8", errors="replace"))
    in_event = False
    props: dict[str, tuple[dict[str, str], str]] = {}
    for line in lines:
        if line == "BEGIN:VEVENT":
            in_event = True
            continue
        if line == "END:VEVENT":
            break
        if in_event:
            name_and_params, _, value = line.partition(":")
            name, *param_parts = name_and_params.split(";")
            params = {}
            for part in param_parts:
                key, _, val = part.partition("=")
                params[key.upper()] = val.strip('"')
            props.setdefault(name.upper(), (params, value))
    start = _ics_datetime(*props["DTSTART"]) if "DTSTART" in props else None
    end = _ics_datetime(*props["DTEND"]) if "DTEND" in props else None
    organizer = ""
    if "ORGANIZER" in props:
        params, value = props["ORGANIZER"]
        address = re.sub(r"^mailto:", "", value, flags=re.I)
        organizer = f"{params['CN']} <{address}>" if params.get("CN") else address
    return IcsEvent(
        start=start,
        end=end,
        summary=_ics_unescape(props.get("SUMMARY", ({}, ""))[1]),
        location=_ics_unescape(props.get("LOCATION", ({}, ""))[1]),
        organizer=organizer,
        url=props.get("URL", ({}, ""))[1].strip(),
    )


def _unfold(text: str) -> list[str]:
    """RFC 5545 unfolding: a line starting with a space or tab continues the previous line."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _ics_unescape(value: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


def _ics_datetime(params: dict[str, str], value: str) -> str:
    """'2026-05-12 10:00 Europe/London' for local times with TZID, '... UTC' for Z, a date for all-day events."""
    value = value.strip()
    if len(value) == 8 or params.get("VALUE", "").upper() == "DATE":
        return datetime.strptime(value[:8], "%Y%m%d").strftime("%Y-%m-%d")
    utc = value.endswith("Z")
    stamp = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S").strftime("%Y-%m-%d %H:%M")
    if utc:
        return f"{stamp} UTC"
    zone = params.get("TZID")
    return f"{stamp} {zone}" if zone else stamp
