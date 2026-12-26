"""Emails that came back, and spam reports, read from the mailbox they return to.

Our Message-ID holds the signed code of the recipient, and a returned email quotes it. Because it
is signed, nobody can get someone else blocked by writing to that mailbox.
"""

import imaplib
import re
import ssl
from dataclasses import dataclass
from email import message_from_bytes, policy

from django.core import signing

from apps.core.tenancy import company_context
from apps.sending.models import SendingServer

from .events import check_health, is_gone, record_bounce, record_complaint
from .links import read_code
from .models import Recipient

REF = re.compile(r"\br\.(\d+-\d+\.[A-Za-z0-9_-]{43})@")
READ_SIZE = 200_000  # the start of a message is enough
AT_ONCE = 500
FIRST_TIME = 1000
TIMEOUT = 20


@dataclass
class Report:
    code: str
    kind: str  # "bounce" or "complaint"
    text: str = ""
    gone: bool = False


# --- Understanding one message ----------------------------------------------


def parse(raw):
    """A Report, or None for anything else, such as an out-of-office answer."""
    message = message_from_bytes(raw, policy=policy.compat32)
    parts = list(message.walk())
    texts = [raw.decode("latin-1")]
    texts += [
        (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        for part in parts
        if part.get_content_maintype() == "text"
    ]
    ref = next((found for text in texts if (found := REF.search(text))), None)
    if ref is None:
        return None
    kinds = {part.get_content_type(): part for part in parts}
    if feedback := kinds.get("message/feedback-report"):
        fields = _fields(feedback)
        spam = fields.get("feedback-type", "").lower() in ("abuse", "fraud", "virus")
        return Report(ref[1], "complaint") if spam else None
    if status := kinds.get("message/delivery-status"):
        fields = _fields(status)
        if fields.get("action", "").lower() != "failed":
            return None  # only delayed: the server is still trying
        reason = fields.get("diagnostic-code", "").partition(";")[2].strip()
        text = " ".join(f"{fields.get('status', '')} {reason}".split())
        return Report(ref[1], "bounce", text[:300], is_gone(text))
    # Old servers write a plain letter instead.
    author = str(message.get("From", "")).lower()
    if "mailer-daemon" in author or "postmaster" in author:
        body = " ".join(" ".join(texts[1:]).split())
        found = is_gone(body)
        return Report(ref[1], "bounce", "The email came back: " + body[:200], found)
    return None


def _fields(part):
    """The "Name: value" lines of a report. Python splits some kinds into blocks, others not."""
    content = part.get_payload()
    blocks = content if isinstance(content, list) else [content]
    text = "\n".join(block if isinstance(block, str) else block.as_string() for block in blocks)
    text = re.sub(r"\r?\n[ \t]+", " ", text)
    found = {}
    for line in text.splitlines():
        name, colon, value = line.partition(":")
        if colon and name.strip():
            found.setdefault(name.strip().lower(), value.strip())
    return found


# --- Acting on it -----------------------------------------------------------


def apply(reports):
    """Save them. Safe to repeat. Returns how many belonged to someone."""
    done, touched = 0, {}
    for report in reports:
        try:
            company, recipient_id = read_code(report.code)
        except signing.BadSignature:
            continue
        with company_context(company):
            person = Recipient.objects.filter(pk=recipient_id).first()
            if person is None:
                continue
            if report.kind == "complaint":
                record_complaint(person)
            else:
                record_bounce(person, report.text, report.gone)
        done += 1
        touched[person.campaign_id] = company
    for campaign_id, company in touched.items():
        with company_context(company):
            check_health(campaign_id)
    return done


# --- Reading the mailbox ----------------------------------------------------


class InboxError(Exception):
    """Written for root."""


def _open(server):
    try:
        box = imaplib.IMAP4_SSL(
            server.inbox_host,
            server.inbox_port,
            ssl_context=ssl.create_default_context(),
            timeout=TIMEOUT,
        )
    except (OSError, imaplib.IMAP4.error) as error:
        raise InboxError(f"The mailbox could not be reached: {error}"[:300]) from error
    try:
        box.login(server.inbox_username, server.inbox_password)
        # Read-only, so we can never change or lose anything in it.
        answer, _ = box.select("INBOX", readonly=True)
    except (OSError, imaplib.IMAP4.error, UnicodeError) as error:
        _close(box)
        raise InboxError("The mailbox refused the username or password.") from error
    if answer != "OK":
        _close(box)
        raise InboxError("The mailbox has no inbox.")
    return box


def _close(box):
    try:
        box.logout()
    except (OSError, imaplib.IMAP4.error):
        pass


def check_inbox(server):
    """Raises InboxError if we cannot get in."""
    _close(_open(server))


def read_inbox(server):
    """Read what is new. The mark moves after each batch is saved, so a crash repeats a few
    messages rather than losing them."""
    box = _open(server)
    try:
        validity = (box.response("UIDVALIDITY")[1] or [b""])[0] or b""
        validity = validity.decode()
        known, _, last = server.inbox_mark.partition(":")
        last = int(last) if known == validity and last else 0
        answer, found = box.uid("SEARCH", None, f"UID {last + 1}:*")
        if answer != "OK":
            raise InboxError("The mailbox could not be searched.")
        # "5:*" always gives the newest message, even when that is older than 5.
        uids = sorted(int(n) for n in (found[0] or b"").split() if int(n) > last)
        uids = uids[-FIRST_TIME:] if not last else uids
        number = 0
        for start in range(0, len(uids), 50):
            chunk = uids[start : start + 50][: AT_ONCE - start]
            if not chunk:
                break
            reports = []
            for uid in chunk:
                answer, data = box.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{READ_SIZE}>)")
                raw = next((item[1] for item in data or [] if isinstance(item, tuple)), None)
                if answer == "OK" and raw and (report := parse(raw)):
                    reports.append(report)
            number += apply(reports)
            SendingServer.objects.filter(pk=server.pk).update(inbox_mark=f"{validity}:{chunk[-1]}")
        return number
    except (OSError, imaplib.IMAP4.error) as error:
        raise InboxError(f"The mailbox stopped answering: {error}"[:300]) from error
    finally:
        _close(box)
