"""Celery looks for jobs here."""

from celery import shared_task

from apps.core.jobs import companies_with

from .engine import run
from .models import Automation


@shared_task
def wake_automations():
    """Every minute."""
    for company_id in companies_with(Automation, is_on=True):
        run.delay(company_id)
