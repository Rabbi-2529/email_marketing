"""Single emails, such as order updates: taking them in, and sending them.

The same promise as for campaigns: an email never leaves twice. Its row is saved as `sending`
just before it is handed over. If we die at that moment it becomes `unsure` and stays so.
"""

import logging
import secrets
from datetime import timedelta
from email.errors import MessageError
from itertools import groupby

from django.db import transaction
from django.utils import timezone

from apps.campaigns.events import about, check_messages, is_gone, record_bounce
from apps.campaigns.links import code_for, unsubscribe_headers, unsubscribe_url
from apps.contacts.models import Contact, Suppression
from apps.contacts.services import active_fields
from apps.core.jobs import company_job
from apps.sending.mail import (
    CannotSend,
    Email,
    check_sender,
    clean_line,
    count_emails,
    give_back,
    raw_for,
    return_path,
)
from apps.sending.models import Message, MonthlyEmails, SendingServer
from apps.sending.providers import SendError, connect
from apps.templates_lib.details import fill_html, fill_text, values_for
from apps.templates_lib.render import plain_text
from apps.templates_lib.services import Draft
from apps.webhooks.outbox import notify

logger = logging.getLogger(__name__)
Status = Message.Status

MOST_AT_ONCE = 20_000_000  # letters of all emails in one request
BATCH = 100
GIVE_UP = timedelta(hours=24)
STUCK = timedelta(minutes=10)
BLOCKED = "This address is on your blocked list."


# --- Taking them in ---------------------------------------------------------


def accept(company, items):
    """Save emails for sending. Returns one Message for each, or None for a blocked address.
    Raises CannotSend or LimitReached if none of them can go."""
    for sender in {item["from"] for item in items}:
        check_sender(company, sender)
    people = {item["to"] for item in items}
    blocked = set(Suppression.objects.filter(email__in=people).values_list("email", flat=True))
    known = {contact.email: contact for contact in Contact.objects.filter(email__in=people)}
    fields, designs = list(active_fields()), {}
    rows = []
    size = 0
    for item in items:
        if item["to"] in blocked:
            rows.append(None)
            continue
        message = Message(
            company=company,
            kind=Message.Kind.API,
            uid=secrets.token_hex(10),
            sender=item["from"],
            from_email=item["from"].email,
            to=item["to"],
            reply_to=item.get("reply_to", ""),
            reference=item.get("reference", ""),
            status=Status.QUEUED,
            retry_at=timezone.now(),
        )
        contact = known.get(message.to) or Contact(email=message.to)
        values = values_for(contact, company, fields, unsubscribe_url(code_for(message)))
        values |= item.get("data", {})
        if design := item.get("template"):
            if design.pk not in designs:
                designs[design.pk] = drawn(company, design)
            subject, message.html, message.text = designs[design.pk].fill(values, set())
            if item.get("subject"):
                subject = fill_text(item["subject"], values)
        else:
            subject = fill_text(item["subject"], values)
            message.html = fill_html(item.get("html", ""), values)
            text = item.get("text") or plain_text(item["html"])
            message.text = fill_text(text, values)
        message.subject = clean_line(subject)[:250]
        size += len(message.html) + len(message.text)
        if size > MOST_AT_ONCE:
            raise CannotSend("These emails are too large together. Send fewer in one request.")
        rows.append(message)
    going = [row for row in rows if row]
    if going:
        with transaction.atomic():
            count_emails(company, len(going))
            Message.objects.bulk_create(going)
            transaction.on_commit(lambda: send_waiting.delay(company.pk))
    return rows


def drawn(company, design):
    draft = Draft(company, design.design, design.subject, design.preheader)
    if draft.problems:
        raise CannotSend(f"The design “{design}” is not finished: {draft.problems[0]['text']}")
    return draft.compile()


# --- Sending them -----------------------------------------------------------


@company_job
def send_waiting(company):
    now = timezone.now()
    due = Message.objects.filter(kind=Message.Kind.API, status=Status.QUEUED, retry_at__lte=now)
    due = due.select_related("sender__domain__server").order_by("retry_at", "pk")[:BATCH]
    rows = list(due)
    lost = [row for row in rows if row.sender is None]
    for row in lost:
        _fail(row, "The From address was removed.", before=Status.QUEUED)

    def server_of(row):
        return row.sender.domain.server_id

    kept = sorted((row for row in rows if row.sender), key=server_of)
    for _, group in groupby(kept, server_of):
        _send_group(company, list(group))
    if len(rows) == BATCH:
        send_waiting.delay(company.pk)


def _send_group(company, rows):
    ready = []
    for row in rows:
        try:
            check_sender(company, row.sender)
            ready.append(row)
        except CannotSend as error:
            _later([row], str(error), timedelta(minutes=10))
    if not ready:
        return
    server = ready[0].sender.domain.server
    ready = ready[: _pace(server, len(ready))]
    if not ready:
        return
    people = [row.to for row in ready]
    blocked = set(Suppression.objects.filter(email__in=people).values_list("email", flat=True))
    bounced = False
    try:
        with connect(server) as send:
            for number, row in enumerate(ready):
                if row.to in blocked:  # since it was taken in
                    _fail(row, BLOCKED, before=Status.QUEUED)
                    continue
                try:
                    raw = _raw(row)
                except (MessageError, ValueError, UnicodeError) as error:
                    logger.warning("Message %s: %s", row.pk, error)
                    _fail(row, "This address cannot be used in an email.", before=Status.QUEUED)
                    continue
                mine = Message.objects.filter(pk=row.pk, status=Status.QUEUED)
                if not mine.update(status=Status.SENDING, updated_at=timezone.now()):
                    continue  # another worker has it
                try:
                    _sent(row, send(raw, row.from_email, row.to, return_path(row.sender.domain)))
                except SendError as error:
                    bounced |= _refused(row, error)
                    if error.kind in ("busy", "server"):
                        _later(ready[number + 1 :], str(error), timedelta(minutes=1))
                        break
    except SendError as error:  # we did not even get in
        _later(ready, str(error), timedelta(minutes=1))
    if bounced:
        check_messages()


@transaction.atomic
def _pace(server, wanted):
    """How many may go now. Order emails do not wait for campaigns, but campaigns then wait a
    little longer, so together they keep to the server's limit."""
    server = SendingServer.objects.select_for_update().get(pk=server.pk)
    if not server.per_hour:
        return wanted
    now = timezone.now()
    start = max(server.next_at or now, now)
    if start - now > timedelta(minutes=2):
        return 0
    number = min(wanted, max(server.per_hour // 60, 1))
    gap = timedelta(hours=number / server.per_hour)
    SendingServer.objects.filter(pk=server.pk).update(next_at=start + gap)
    return number


def _raw(row):
    code, headers = code_for(row), {}
    if unsubscribe_url(code) in row.html + row.text:
        headers = unsubscribe_headers(code)
    email = Email(row.to, row.subject, row.text, row.html, headers, row.reply_to, ref=code)
    return raw_for(email, row.sender)


@transaction.atomic
def _sent(row, provider_id):
    Message.objects.filter(pk=row.pk, status=Status.SENDING).update(
        status=Status.SENT, sent_at=timezone.now(), provider_id=provider_id, error="",
        html="", text="",
    )  # fmt: skip
    notify("delivered", about(row))


def _refused(row, error):
    """Returns whether the address turned out not to exist."""
    if error.kind == "unsure":
        Message.objects.filter(pk=row.pk).update(
            status=Status.UNSURE, error=str(error), html="", text=""
        )
        return False
    if error.kind == "address":
        gone = is_gone(str(error))
        _fail(row, str(error), tell=not gone)
        if gone:
            record_bounce(row, str(error), gone=True)
        return gone
    _later([row], str(error), timedelta(minutes=min(2**row.tries, 60)), before=Status.SENDING)
    return False


def _later(rows, reason, wait, before=Status.QUEUED):
    """Try again after a while, for one day."""
    now = timezone.now()
    for row in rows:
        if now - row.created_at > GIVE_UP:
            _fail(row, reason, before=before)
        else:
            Message.objects.filter(pk=row.pk, status=before).update(
                status=Status.QUEUED, retry_at=now + wait, tries=min(row.tries + 1, 1000),
                error=reason[:300],
            )  # fmt: skip


@transaction.atomic
def _fail(row, reason, before=Status.SENDING, tell=True):
    if Message.objects.filter(pk=row.pk, status=before).update(
        status=Status.FAILED, error=reason[:300], html="", text=""
    ):
        month = timezone.localtime(row.created_at).date().replace(day=1)
        give_back(1, MonthlyEmails.objects.filter(month=month).first())
        if tell:
            notify("failed", about(row) | {"detail": reason[:300]})


@company_job
def go_on(company):
    """Every minute: what is due, and what a restart left in the middle."""
    Message.objects.filter(
        kind=Message.Kind.API, status=Status.SENDING, updated_at__lte=timezone.now() - STUCK
    ).update(
        status=Status.UNSURE, html="", text="",
        error="The server stopped at this moment. Not sent again, to avoid a second copy.",
    )  # fmt: skip
    send_waiting.delay(company.pk)
