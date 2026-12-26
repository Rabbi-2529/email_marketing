"""Celery looks for jobs here."""

from celery import shared_task
from django.utils import timezone

from apps.core.jobs import companies_with

from .engine import advance, prepare, run_lane  # noqa: F401
from .models import Campaign, Lane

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
