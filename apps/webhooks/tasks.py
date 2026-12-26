"""Celery looks for jobs here."""

from celery import shared_task

from apps.core.jobs import companies_with

from .models import Call, Notice
from .outbox import clean_up, deliver, resume  # noqa: F401


@shared_task
def wake_webhooks():
    for company_id in companies_with(Notice, sent_at=None, webhook__is_active=True):
        resume.delay(company_id)


@shared_task
def clean_webhooks():
    for company_id in {*companies_with(Notice), *companies_with(Call)}:
        clean_up.delay(company_id)
