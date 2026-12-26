"""Building one email and sending it. Every single email goes through `send_message`."""

from dataclasses import dataclass, field
from datetime import timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, make_msgid

import dkim
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.billing.access import access_for
from apps.billing.usage import require_room
from apps.contacts.models import Suppression, clean_email

from .models import Message, MonthlyEmails, SendingServer
from .providers import SendError, connect

TESTS_PER_HOUR = 30
SIGNED = (
    "From", "To", "Subject", "Date", "Message-ID", "Reply-To", "MIME-Version", "Content-Type",
    "List-Unsubscribe", "List-Unsubscribe-Post",
)  # fmt: skip


class CannotSend(Exception):
    """Refused before sending. The message is written for the person using the panel."""


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""
    headers: dict = field(default_factory=dict)


def _line(text):
    """Header text on one line, so nothing can add headers of its own."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def build(email, *, from_name, from_email, reply_to="", domain=None):
    """The raw bytes. With `domain`, signed with that domain's key."""
    message = EmailMessage(policy=SMTP)
    message["From"] = Address(_line(from_name), addr_spec=from_email)
    message["To"] = Address(addr_spec=email.to)
    message["Subject"] = _line(email.subject)
    message["Date"] = format_datetime(timezone.now())
    message["Message-ID"] = make_msgid(domain=from_email.rpartition("@")[2])
    if reply_to:
        message["Reply-To"] = Address(addr_spec=reply_to)
    for name, value in email.headers.items():
        message[name] = _line(value)
    message.set_content(email.text)
    if email.html:
        message.add_alternative(email.html, subtype="html")
    raw = message.as_bytes()
    if domain is None:
        return raw
    signature = dkim.sign(
        raw,
        domain.selector.encode(),
        domain.name.encode(),
        domain.private_key.encode(),
        include_headers=[name.encode() for name in SIGNED if name in message],
    )
    return signature + raw


def raw_for(email, sender):
    """SES signs by itself with the same key, so it is given the email unsigned."""
    domain = sender.domain
    sign = domain.server.kind != SendingServer.Kind.SES
    return build(
        email,
        from_name=sender.name,
        from_email=sender.email,
        reply_to=sender.reply_to,
        domain=domain if sign else None,
    )


def return_path(domain):
    return f"bounces@{domain.return_domain}" if domain.server.return_host else ""


def count_emails(company, number):
    """Take `number` emails from this month's allowance, or raise LimitReached.
    Call inside a transaction."""
    require_room(company, "emails", number)
    month, _ = MonthlyEmails.objects.get_or_create(month=MonthlyEmails.this_month())
    MonthlyEmails.objects.filter(pk=month.pk).update(count=F("count") + number)
    return month


def give_back(month, number):
    MonthlyEmails.objects.filter(pk=month.pk, count__gte=number).update(count=F("count") - number)


def check_sender(company, sender):
    """The rules every kind of sending shares."""
    if not access_for(company).can_write:
        raise CannotSend("Your package is not active, so emails are paused.")
    if not sender.domain.is_ready:
        raise CannotSend(f"{sender.domain} is not ready for sending. Check its DNS records.")


def send_message(company, sender, email, *, kind, by=None):
    """Send one email now. Returns its Message, which says whether it worked."""
    email.to = clean_email(email.to)
    check_sender(company, sender)
    if Suppression.objects.filter(email=email.to).exists():
        raise CannotSend(f"{email.to} is on your blocked list.")
    if kind == Message.Kind.TEST:
        recent = Message.objects.filter(
            kind=kind, created_at__gte=timezone.now() - timedelta(hours=1)
        )
        if recent.count() >= TESTS_PER_HOUR:
            raise CannotSend("That is a lot of tests. Wait an hour and try again.")
    raw = raw_for(email, sender)
    with transaction.atomic():
        month = count_emails(company, 1)
        message = Message.objects.create(
            kind=kind,
            sender=sender,
            from_email=sender.email,
            to=email.to,
            subject=_line(email.subject)[:250],
            by=by,
        )
    try:
        with connect(sender.domain.server) as send:
            message.provider_id = send(raw, sender.email, email.to, return_path(sender.domain))
        message.status = Message.Status.SENT
    except SendError as error:
        message.status, message.error = Message.Status.FAILED, str(error)
        give_back(month, 1)
    message.save()
    return message
