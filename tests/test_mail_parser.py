"""Shared .eml/IMAP parser (mail_parser.parse_message). Each case pins a
behaviour that differed between the old glob and IMAP parsers, or a crash
one of them had, so the merged parser can't silently regress either side.
"""
import os
from datetime import datetime
from email.utils import getaddresses, parseaddr

from mailextractor.app.poller.mail_parser import parse_message
from tests.conftest import EXAMPLE_DATA_DIR

EMAILS_DIR = os.path.join(EXAMPLE_DATA_DIR, "emails")

HEAD = "From: a@example.com\r\nTo: b@example.com\r\nSubject: s\r\nDate: Thu, 03 Dec 2026 10:00:00 +0000\r\n"
TEXT = "Content-Type: text/plain; charset=utf-8\r\n\r\nhello"


def _single(content_type, body, headers=HEAD):
    return (headers + f"MIME-Version: 1.0\r\nContent-Type: {content_type}\r\n\r\n").encode() + body


def _multipart(*parts, headers=HEAD):
    raw = headers + 'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="B"\r\n\r\n'
    for part in parts:
        raw += "--B\r\n" + part + "\r\n"
    return (raw + "--B--\r\n").encode()


def _attachment(disposition, extra=""):
    return f"Content-Type: application/pdf{extra}\r\nContent-Disposition: {disposition}\r\nContent-Transfer-Encoding: base64\r\n\r\naGVsbG8="


def test_example_emails_parse():
    for name in sorted(os.listdir(EMAILS_DIR)):
        with open(os.path.join(EMAILS_DIR, name), "rb") as f:
            parsed = parse_message(f.read())
        assert parsed["hash"], name
        for att in parsed["attachments"]:
            assert att["filename"] and isinstance(att["content"], bytes), name


def test_basic_fields_and_date():
    parsed = parse_message(_single("text/plain", b"hi", headers=HEAD + "Message-ID: <id@x>\r\n"))
    assert (parsed["subject"], parsed["sender"], parsed["recipient"]) == ("s", "a@example.com", "b@example.com")
    assert parsed["message_id"] == "<id@x>"
    assert parsed["date"] == datetime(2026, 12, 3, 10, 0)
    assert parsed["body"] == "hi"


def test_unparseable_or_missing_date_is_none():
    bad = parse_message(b"Date: not a date\r\nDate: Thu, 03 Dec 2026 10:00:00 +0000\r\n\r\nx")
    assert bad["date"] is None and bad["date_header"] == "not a date"  # first one, the one parsed
    missing = parse_message(b"Subject: x\r\n\r\nx")
    assert missing["date"] is None and missing["date_header"] is None


def test_encoded_and_folded_headers_are_decoded_and_unfolded():
    headers = (
        "From: =?utf-8?q?J=C3=B6rg?= <j@x.com>\r\nTo: a@x.com,\r\n b@x.com\r\n"
        "Subject: Re: =?utf-8?q?S=C4=85skaita?= #42\r\n"
    )
    parsed = parse_message(_single("text/plain", b"x", headers=headers))
    assert parsed["sender"] == "Jörg <j@x.com>"
    assert parsed["recipient"] == "a@x.com, b@x.com"
    assert parsed["subject"] == "Re: Sąskaita #42"


def test_raw_utf8_header():
    parsed = parse_message("Subject: Sąskaita faktūra\r\n\r\nx".encode())
    assert parsed["subject"] == "Sąskaita faktūra"


def test_address_headers_kept_as_written():
    # The default policy would render these as '<>', '"John Q. Public" <...>' and drop the comment
    for raw in ["<<<not an address>>>", "John Q. Public <j@x.com>", "a@b.com (comment)", "<only@x.com>"]:
        assert parse_message(f"From: {raw}\r\n\r\nx".encode())["sender"] == raw


def test_decoded_display_name_with_separator_is_quoted():
    # Unquoted, 'Doe, J <j@x.com>' parses as two addresses and parseaddr gives up
    for encoded in ("=?utf-8?q?Doe=2C_J?=", "=?utf-8?b?RG9lLCBK?="):  # 'Doe, J', Q and B encodings
        parsed = parse_message(f"From: {encoded} <j@x.com>\r\nTo: =?utf-8?q?J=C3=B6rg?= <a@x.com>, b@x.com\r\n\r\nx".encode())
        assert parsed["sender"] == '"Doe, J" <j@x.com>'
        assert parseaddr(parsed["sender"]) == ("Doe, J", "j@x.com")
        assert parsed["raw_headers"]["From"] == '"Doe, J" <j@x.com>'
        assert parsed["recipient"] == "Jörg <a@x.com>, b@x.com"
    # A raw comma inside an encoded word is invalid (RFC 2047); keep the plain decoded text
    assert parse_message(b"From: =?utf-8?q?Doe,_J?= <j@x.com>\r\n\r\nx")["sender"]


def test_address_comments_do_not_hide_the_address():
    # Comments are kept as written; the matching steps parse addresses with getaddresses
    parsed = parse_message(b"To: inbox@x.com (Invoices)\r\n\r\nx")
    assert getaddresses([parsed["recipient"]]) == [("Invoices", "inbox@x.com")]


def test_bad_header_encodings_do_not_crash():
    # Both used to crash the IMAP parser (LookupError / HeaderParseError)
    assert parse_message(b"Subject: =?x-unknown?q?abc?=\r\n\r\nx")["subject"] == "abc"
    assert parse_message(b"Subject: =?utf-8?b?not-base64!!?=\r\n\r\nx")["subject"]


def test_empty_header_is_none():
    assert parse_message(b"Subject:\r\n\r\nx")["subject"] is None


def test_body_charsets():
    assert parse_message(_single("text/plain; charset=iso-8859-1", b"R\xe9sum\xe9"))["body"] == "Résumé"
    assert parse_message(_single("text/plain; charset=windows-1257", b"S\xe0skaita"))["body"] == "Sąskaita"
    # No charset declared: UTF-8, not ASCII
    assert parse_message(_single("text/plain", "café".encode()))["body"] == "café"
    # Unknown charset falls back to UTF-8 instead of raising
    assert parse_message(_single("text/plain; charset=x-unknown", b"abc"))["body"] == "abc"


def test_html_only_gets_plain_body():
    parsed = parse_message(_single("text/html; charset=utf-8", b"<p>Hello <b>there</b></p>"))
    assert parsed["html_body"] == "<p>Hello <b>there</b></p>"
    assert parsed["body"] == "Hello\nthere"


def test_inline_body_part_is_used():
    parsed = parse_message(_multipart("Content-Type: text/plain\r\nContent-Disposition: inline\r\n\r\ninline body"))
    assert parsed["body"] == "inline body"


def test_empty_first_text_part_is_skipped():
    parsed = parse_message(_multipart("Content-Type: text/plain\r\n\r\n", "Content-Type: text/plain\r\n\r\nsecond"))
    assert parsed["body"] == "second"


def test_attachments():
    parsed = parse_message(_multipart(TEXT, _attachment('attachment; filename="a.pdf"')))
    assert parsed["attachments"] == [{"filename": "a.pdf", "content_type": "application/pdf", "size": 5, "content": b"hello"}]
    assert parsed["body"] == "hello"


def test_capitalised_attachment_disposition():
    parsed = parse_message(_multipart(TEXT, _attachment('Attachment; filename="cap.pdf"')))
    assert [a["filename"] for a in parsed["attachments"]] == ["cap.pdf"]


def test_encoded_attachment_filenames():
    rfc2047 = _attachment('attachment; filename="=?utf-8?q?S=C4=85skaita.pdf?="')
    rfc2231 = _attachment("attachment; filename*=utf-8''S%C4%85skaita.pdf")
    for part in (rfc2047, rfc2231):
        assert parse_message(_multipart(TEXT, part))["attachments"][0]["filename"] == "Sąskaita.pdf"


def test_nameless_attachment_gets_placeholder():
    # attachments.filename is NOT NULL: None used to fail the insert (glob) or be dropped (IMAP)
    parsed = parse_message(_multipart(TEXT, _attachment("attachment")))
    assert parsed["attachments"][0]["filename"] == "attachment.pdf"


FORWARDED = (
    'Content-Type: message/rfc822\r\nContent-Disposition: attachment; filename="fwd.eml"\r\n\r\n'
    'Subject: inner\r\nContent-Type: multipart/mixed; boundary="I"\r\n\r\n'
    "--I\r\nContent-Type: text/plain\r\n\r\ninner body\r\n"
    '--I\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename="inner.pdf"\r\n'
    "Content-Transfer-Encoding: base64\r\n\r\naGVsbG8=\r\n--I--"
)


def test_forwarded_email_attachment_keeps_content():
    att = parse_message(_multipart(TEXT, FORWARDED))["attachments"][0]
    assert att["filename"] == "fwd.eml"
    assert att["size"] > 0 and b"Subject: inner" in att["content"]


def test_forwarded_email_attachments_pulled_up_but_not_its_body():
    # Outer email is HTML-only: the forwarded email's text must not become the body
    html = "Content-Type: text/html; charset=utf-8\r\n\r\n<p>outer</p>"
    parsed = parse_message(_multipart(html, FORWARDED))
    assert parsed["body"] == "outer"
    assert [a["filename"] for a in parsed["attachments"]] == ["fwd.eml", "inner.pdf"]


def test_inline_pdf_is_an_attachment():
    # Apple Mail style
    parsed = parse_message(_multipart(TEXT, _attachment('inline; filename="inv.pdf"', '; name="inv.pdf"')))
    assert [a["filename"] for a in parsed["attachments"]] == ["inv.pdf"]
    assert parsed["body"] == "hello"


def test_named_part_without_disposition_is_an_attachment():
    scan = 'Content-Type: application/pdf; name="scan.pdf"\r\nContent-Transfer-Encoding: base64\r\n\r\naGVsbG8='
    assert [a["filename"] for a in parse_message(_multipart(TEXT, scan))["attachments"]] == ["scan.pdf"]


def test_image_embedded_in_html_is_not_an_attachment():
    related = (
        'Content-Type: multipart/related; boundary="R"\r\n\r\n'
        "--R\r\nContent-Type: text/html\r\n\r\n<img src=\"cid:logo\">\r\n"
        '--R\r\nContent-Type: image/png; name="logo.png"\r\nContent-ID: <logo>\r\nContent-Disposition: inline; filename="logo.png"\r\n'
        "Content-Transfer-Encoding: base64\r\n\r\naGVsbG8=\r\n--R--"
    )
    assert parse_message(_multipart(related))["attachments"] == []


def test_inline_image_outside_html_is_an_attachment():
    image = 'Content-Type: image/png\r\nContent-Disposition: inline; filename="photo.png"\r\nContent-Transfer-Encoding: base64\r\n\r\naGVsbG8='
    parsed = parse_message(_multipart(TEXT, image))
    assert [a["filename"] for a in parsed["attachments"]] == ["photo.png"] and parsed["body"] == "hello"


def test_raw_headers_decoded_last_occurrence_wins():
    headers = HEAD + "X-Custom: =?utf-8?q?=C4=85?=\r\nReceived: from a\r\nReceived: from b\r\n"
    raw_headers = parse_message(_single("text/plain", b"x", headers=headers))["raw_headers"]
    assert raw_headers["X-Custom"] == "ą"
    assert raw_headers["Received"] == "from b"
    assert raw_headers["Content-Type"] == "text/plain"


def test_hash_depends_on_subject_sender_recipient_date():
    a = parse_message(_single("text/plain", b"x"))
    b = parse_message(_single("text/plain", b"different body"))
    c = parse_message(_single("text/plain", b"x", headers=HEAD.replace("Subject: s", "Subject: t")))
    assert a["hash"] == b["hash"] != c["hash"]
