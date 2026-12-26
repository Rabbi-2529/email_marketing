"""Celery looks for jobs here."""

from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.core.jobs import companies_with, company_job

from .importer import drop_drafts, run_import  # noqa: F401
from .models import ImportJob

FAILED = ImportJob.Status.FAILED


@shared_task
def clean_imports():
    """Files nobody imported hold personal data, so they do not stay."""
    for status in (ImportJob.Status.DRAFT, FAILED):
        for company_id in companies_with(ImportJob, status=status):
            clean_company.delay(company_id)


@company_job
def clean_company(company):
    drop_drafts()
    old = timezone.now() - timedelta(days=7)
    for job in ImportJob.objects.filter(status=FAILED, created_at__lt=old).exclude(file=""):
        job.file.delete()
