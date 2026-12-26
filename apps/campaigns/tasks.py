"""Celery looks for jobs here."""

from celery import shared_task
from django.utils import timezone

from apps.core.jobs import companies_with
from apps.sending.models import SendingServer

from .engine import advance, prepare, run_lane  # noqa: F401
from .models import Campaign, Lane
from .returns import InboxError, read_inbox

State = Campaign.Status


@shared_task
def wake_campaigns():
    """Every minute: start what is due, and carry on what a restart left behind."""
    now = timezone.now()
    ids = {
        *companies_with(Campaign, status__in=(State.PREPARING, State.SENDING)),
        *companies_with(Campaign, status=State.SCHEDULED, send_at__lte=now),
        *companies_with(Lane, busy_until__lte=now),
    }
    for company_id in ids:
        advance.delay(company_id)


@shared_task
def read_returned_emails():
    """Every five minutes: bounces and spam reports, for each server with a mailbox."""
    for pk in SendingServer.objects.exclude(inbox_host="").values_list("pk", flat=True):
        read_one_inbox.delay(pk)


@shared_task
def read_one_inbox(pk):
    server = SendingServer.objects.exclude(inbox_host="").filter(pk=pk).first()
    if server is None:
        return
    problem = ""
    try:
        read_inbox(server)
    except InboxError as error:
        problem = str(error)
    SendingServer.objects.filter(pk=pk).update(inbox_read_at=timezone.now(), inbox_problem=problem)
