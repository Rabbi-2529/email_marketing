"""Building one email and sending it. Every single email goes through `send_message`."""

from dataclasses import dataclass, field
from datetime import timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, make_msgid

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.billing.access import access_for
from apps.billing.usage import require_room
from apps.contacts.models import Suppression, clean_email

from .models import Hold, Message, MonthlyEmails, SendingServer
from .providers import SendError, connect
from .signing import sign

TESTS_PER_HOUR = 30
# Plain ASCII on the wire, so no server on the way has to change the email and break its signature.
WIRE = SMTP.clone(cte_type="7bit")


class CannotSend(Exception):
    """Refused before sending. The message is written for the person using the panel."""


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""
    headers: dict = field(default_factory=dict)
    reply_to: str = ""  # instead of the sender's own
    ref: str = ""  # goes into the Message-ID, so a returned email says whose it was


def clean_line(text):
    """Header text on one line, so nothing can add headers of its own."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def build(email, *, from_name, from_email, reply_to="", domain=None):
    """The raw bytes. With `domain`, signed with that domain's key."""
    message = EmailMessage(policy=WIRE)
    message["From"] = Address(clean_line(from_name), addr_spec=from_email)
    message["To"] = Address(addr_spec=email.to)
    message["Subject"] = clean_line(email.subject)
    message["Date"] = format_datetime(timezone.now())
    host = from_email.rpartition("@")[2]
    ident = f"<r.{email.ref}@{host}>" if email.ref else make_msgid(domain=host)
    if reply_to:
        message["Reply-To"] = Address(addr_spec=reply_to)
    message.set_content(email.text)
    if email.html:
        message.add_alternative(email.html, subtype="html")
    # Added by hand: Python would break up a long link, and then inboxes cannot read it.
    headers = {"Message-ID": ident, **email.headers}
    extra = "".join(f"{name}: {clean_line(value)}\r\n" for name, value in headers.items())
    raw = extra.encode("ascii", "replace") + message.as_bytes()
    return sign(raw, domain) if domain else raw


def raw_for(email, sender):
    """SES signs by itself with the same key, so it is given the email unsigned."""
    domain = sender.domain
    sign = domain.server.kind != SendingServer.Kind.SES
    return build(
        email,
        from_name=sender.name,
        from_email=sender.email,
        reply_to=email.reply_to or sender.reply_to,
        domain=domain if sign else None,
    )


def return_path(domain):
    if domain.server.return_host:
        return f"bounces@{domain.return_domain}"
    return domain.server.bounce_address


def count_emails(company, number):
    """Take `number` emails from this month's allowance, or raise LimitReached.
    Call inside a transaction."""
    require_room(company, "emails", number)
    month, _ = MonthlyEmails.objects.get_or_create(month=MonthlyEmails.this_month())
    MonthlyEmails.objects.filter(pk=month.pk).update(count=F("count") + number)
    return month


def give_back(number, month=None):
    """Return what was taken but not sent."""
    month = month.month if month else MonthlyEmails.this_month()
    MonthlyEmails.objects.filter(month=month, count__gte=number).update(count=F("count") - number)


def check_sender(company, sender):
    """The rules every kind of sending shares."""
    if not access_for(company).can_write:
        raise CannotSend("Your package is not active, so emails are paused.")
    if Hold.objects.filter(lifted_at=None).exists():
        raise CannotSend(
            "Sending is stopped, because too many emails bounced or were marked as spam. "
            "Contact support."
        )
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
            subject=clean_line(email.subject)[:250],
            by=by,
        )
    try:
        with connect(sender.domain.server) as send:
            message.provider_id = send(raw, sender.email, email.to, return_path(sender.domain))
        message.status = Message.Status.SENT
    except SendError as error:
        message.status, message.error = Message.Status.FAILED, str(error)
        give_back(1, month)
    message.save()
    return message
