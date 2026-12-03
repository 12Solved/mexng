"""Turns a raw RFC 822 message into the dict both mail providers yield.

Pure: no logging, no I/O. Providers add their own fields (imap_uid,
email_account) and log problems such as an unparseable Date header.
"""
import hashlib
import mimetypes
from datetime import datetime, timezone
from email import policy
from email.headerregistry import HeaderRegistry
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from typing import Optional

from bs4 import BeautifulSoup

# Every header read as unstructured text: encoded words decoded, folding
# removed, otherwise as written. The default policy re-renders address
# headers, which drops text it can't parse ('<<<garbage>>>' -> '<>'),
# strips comments and adds quotes, changing what's stored and hashed.
_UNSTRUCTURED = HeaderRegistry(use_default_map=False)

_ADDRESS_HEADERS = {"from", "to", "cc", "bcc", "reply-to", "sender", "delivered-to", "resent-from", "resent-to", "resent-cc"}
_ADDRESS_SPECIALS = set('()<>@,;:\\".[]')


def _html_to_plain(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    return soup.get_text(separator="\n", strip=True)


def to_naive_utc(dt: Optional[datetime]) -> Optional[datetime]:
    """Naive UTC, avoids crashing when comparing dates that differ in tz-awareness."""
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _parse_date(date_str: Optional[str]) -> Optional[datetime]:
    """None for a missing or unparseable Date header; callers decide whether to log."""
    if not date_str:
        return None
    try:
        return to_naive_utc(parsedate_to_datetime(date_str))
    except Exception:
        return None


def _compute_hash(subject: Optional[str], sender: Optional[str], recipient: Optional[str], date: Optional[datetime]) -> str:
    """The dedup/checkpoint key."""
    return hashlib.sha256(f"{subject}|{sender}|{recipient}|{date.isoformat() if date else ''}".encode()).hexdigest()


def _header_text(name: str, raw: str) -> Optional[str]:
    unfolded = raw.replace("\r", "").replace("\n", "")
    # lstrip only: a value folded onto its own line starts with whitespace,
    # but trailing whitespace is part of the value (and of the hash)
    text = str(_UNSTRUCTURED(name, unfolded)).lstrip() or None
    if text and "=?" in unfolded and name.lower() in _ADDRESS_HEADERS:
        return _requote_addresses(unfolded) or text
    return text


def _requote_addresses(unfolded: str) -> Optional[str]:
    """Decoding can expose a separator inside a display name
    ('=?utf-8?q?Doe,_J?= <j@x>' -> 'Doe, J <j@x>'), which then parses as two
    addresses. Parse the still-encoded value instead and quote names that
    need it. None if it doesn't parse cleanly, to keep the plain text."""
    out = []
    for name, addr in getaddresses([unfolded]):
        if "@" not in addr:
            return None
        name = str(_UNSTRUCTURED("x", name)).strip() if name else ""
        if not name:
            out.append(addr)
        elif _ADDRESS_SPECIALS & set(name):
            quoted = name.replace("\\", "\\\\").replace('"', '\\"')
            out.append(f'"{quoted}" <{addr}>')
        else:
            out.append(f"{name} <{addr}>")
    return ", ".join(out) or None


def _decode_text(part: EmailMessage) -> str:
    payload = part.get_payload(decode=True) or b""
    # Undeclared charset: UTF-8 is far likelier in practice than ASCII
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _attachment(part: EmailMessage) -> dict:
    content_type = part.get_content_type()
    content = part.get_payload(decode=True)
    if content_type == "message/rfc822":
        # Forwarded email: keep the attached message itself as an .eml
        content = part.get_payload(0).as_bytes()
    elif content is None and part.is_multipart():
        content = part.as_bytes()
    content = content or b""
    # Attachments always get a name: steps match on it and the DB column is NOT NULL
    filename = part.get_filename() or f"attachment{mimetypes.guess_extension(content_type) or '.bin'}"
    return {
        "filename": filename,
        "content_type": content_type,
        "size": len(content),
        "content": content,
    }


def _extract_parts(msg: EmailMessage):
    attachments = []
    bodies = {"text/plain": None, "text/html": None}

    def visit(part: EmailMessage, in_related: bool = False, in_attached: bool = False):
        content_type = part.get_content_type()
        disposition = part.get_content_disposition()  # lowercased, so 'Attachment' counts too

        if disposition == "attachment" or content_type == "message/rfc822":
            attachments.append(_attachment(part))
            # Still pull up an attached email's own attachments (workflows reach
            # invoices sent with "forward as attachment" this way), never its body
            children = part.get_payload() if part.is_multipart() else []
            for child in children:
                visit(child, in_attached=True)
            return

        if part.is_multipart():
            for child in part.iter_parts():
                visit(child, in_related=content_type == "multipart/related", in_attached=in_attached)
            return

        if content_type in bodies and not part.get_filename():
            # Bodies may be marked 'inline' (Apple Mail); empty parts are skipped
            # so a blank first part doesn't hide the real one
            if not in_attached and bodies[content_type] is None:
                text = _decode_text(part)
                if text.strip():
                    bodies[content_type] = text
            return

        if in_related and part.get("Content-ID"):
            return  # image embedded in the HTML (logo, signature), not a file

        # Anything else is a file, whatever its disposition: Apple Mail sends
        # PDFs as 'inline; filename=...', scanners often send no disposition
        attachments.append(_attachment(part))

    visit(msg)
    return attachments, bodies["text/html"], bodies["text/plain"]


def parse_message(raw: bytes) -> dict:
    """Parse raw message bytes into the fields shared by all providers (plus 'hash')."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)

    raw_headers = {}   # last occurrence wins, as before
    first = {}         # first occurrence per lowercased name, like msg.get()
    for name, raw_value in msg.raw_items():
        value = _header_text(name, raw_value)
        raw_headers[name] = value or ""
        first.setdefault(name.lower(), value)

    attachments, html_body, plain_body = _extract_parts(msg)
    body = plain_body if plain_body is not None else (_html_to_plain(html_body) if html_body else "")

    subject = first.get("subject")
    sender = first.get("from")
    recipient = first.get("to")
    date_header = first.get("date")
    date = _parse_date(date_header)

    return {
        "message_id": first.get("message-id"),
        "subject": subject,
        "sender": sender,
        "recipient": recipient,
        "date": date,
        "date_header": date_header,  # the Date value actually parsed, for providers' warnings
        "body": body,
        "html_body": html_body,
        "raw_headers": raw_headers,
        "attachments": attachments,
        "hash": _compute_hash(subject, sender, recipient, date),
    }
