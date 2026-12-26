"""Celery looks for jobs here."""

from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.core.jobs import companies_with, company_job
from apps.sending.models import Message

from .messages import STUCK, go_on, send_waiting  # noqa: F401
from .models import SavedAnswer


@shared_task
def wake_messages():
    now, status = timezone.now(), Message.Status
    ids = {
        *companies_with(Message, kind="api", status=status.QUEUED, retry_at__lte=now),
        *companies_with(Message, kind="api", status=status.SENDING, updated_at__lte=now - STUCK),
    }
    for company_id in ids:
        go_on.delay(company_id)


@shared_task
def clean_answers():
    for company_id in companies_with(SavedAnswer):
        forget_answers.delay(company_id)


@company_job
def forget_answers(company):
    SavedAnswer.objects.filter(created_at__lt=timezone.now() - timedelta(days=2)).delete()
