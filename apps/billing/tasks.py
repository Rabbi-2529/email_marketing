"""Celery looks for jobs here."""

import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.core.jobs import companies_with, company_job

from .checkouts import ask_gateway
from .gateway import GatewayError
from .models import Checkout

logger = logging.getLogger(__name__)
OPEN = Checkout.Status.OPEN


@shared_task
def wake_checkouts():
    now = timezone.now()
    for company_id in companies_with(
        Checkout, status=OPEN, created_at__lte=now - timedelta(minutes=5)
    ):
        look_again.delay(company_id)


@company_job
def look_again(company):
    """The customer may have closed the browser right after paying."""
    now = timezone.now()
    waiting = Checkout.objects.filter(status=OPEN, created_at__lte=now - timedelta(minutes=5))
    for checkout in waiting:
        try:
            checkout = ask_gateway(company, checkout.number)
        except GatewayError as error:
            logger.warning("Checkout %s: %s", checkout.number, error)
            continue
        if checkout.status == OPEN and checkout.created_at < now - timedelta(days=1):
            Checkout.objects.filter(pk=checkout.pk, status=OPEN).update(
                status=Checkout.Status.CLOSED, note="No payment arrived within a day."
            )
