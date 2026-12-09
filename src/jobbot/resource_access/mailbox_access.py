"""ResourceAccess: read-only iCloud IMAP.

Read-only by construction: the INBOX is selected readonly and messages are fetched with BODY.PEEK, so nothing is marked
read, moved or deleted. Attachments are decoded only for messages the caller accepts, and only the parts it accepts.
Which messages count as job mail is decided by the caller (reply_engine), not here. Each accepted message is archived
as raw RFC822 in bronze before anything is decided about it; parse_raw() replays the same bytes for rebuild.
"""

from __future__ import annotations

import datetime as dt
import email
import imaplib
import re
from collections.abc import Callable
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime

from jobbot.contracts import Attachment, MailBatch, MailMessage
from jobbot.resource_access import raw_store
from jobbot.utilities import config
from jobbot.utilities.config import require_secret
from jobbot.utilities.http import inject_trust_store, require_network


def fetch_recent(
    days: int,
    *,
    wants_message: Callable[[MailMessage], bool],
    wants_attachment: Callable[[Attachment], bool],
) -> MailBatch:
    """Messages from the last `days` days. Attachments are attached only where both callbacks say yes."""
    require_network("icloud")
    inject_trust_store()
    password = require_secret("icloud")
    connection = imaplib.IMAP4_SSL(config.MAILBOX_HOST, config.MAILBOX_PORT)
    try:
        connection.login(config.MAILBOX_USER, password)
        connection.select("INBOX", readonly=True)
        since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
        _, data = connection.search(None, "SINCE", since)
        ids = data[0].split()
        messages: list[MailMessage] = []
        for message_id in ids:
            _, parts = connection.fetch(message_id, "(BODY.PEEK[])")
            raw = parts[0][1]
            parsed = email.message_from_bytes(raw)
            message = _to_mail(parsed)
            if wants_message(message):
                raw_store.record("email", "icloud", raw, ext="eml", query={"msg_id": message.msg_id})
                message.attachments = [a for a in _attachments(parsed) if wants_attachment(a)]
            messages.append(message)
        return MailBatch(total=len(ids), messages=messages)
    finally:
        connection.logout()


def parse_raw(raw: bytes) -> MailMessage:
    """A message from its archived RFC822 bytes, with every attachment (the caller filters them). Used by rebuild."""
    parsed = email.message_from_bytes(raw)
    message = _to_mail(parsed)
    message.attachments = _attachments(parsed)
    return message


def _dec(value: str | None) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _body_text(msg: Message) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    text = ""
    for part in parts:
        ctype = part.get_content_type()
        if ctype in ("text/plain", "text/html") and "attachment" not in str(part.get("Content-Disposition", "")):
            try:
                body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:
                continue
            if ctype == "text/html":
                body = _strip_html(body)
            text += "\n" + body
            if ctype == "text/plain":
                break
    return " ".join(text.split())[:5000]


def _strip_html(markup: str) -> str:
    without_code = re.sub(r"(?is)<(script|style).*?</\1>", " ", markup)
    return re.sub(r"<[^>]+>", " ", without_code)


def _to_mail(msg: Message) -> MailMessage:
    raw_date = msg.get("Date")
    try:
        received = parsedate_to_datetime(raw_date).isoformat()
    except Exception:
        received = raw_date or ""
    from_header = _dec(msg.get("From"))
    return MailMessage(
        msg_id=msg.get("Message-ID") or f"{raw_date}|{msg.get('From')}",
        received=received,
        sender=parseaddr(from_header)[1],
        from_header=from_header,
        subject=_dec(msg.get("Subject")),
        body=_body_text(msg),
    )


def _attachments(msg: Message) -> list[Attachment]:
    found: list[Attachment] = []
    for part in msg.walk():
        filename = part.get_filename()
        if not filename:
            continue
        data = part.get_payload(decode=True) or b""
        found.append(
            Attachment(
                filename=_dec(filename),
                content_type=part.get_content_type(),
                size=len(data),
                data=data,
            )
        )
    return found
