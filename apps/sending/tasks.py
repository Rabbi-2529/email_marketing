from celery import shared_task

from apps.companies.models import Company
from apps.core.jobs import company_job

from . import blocklists
from .domains import check_domain
from .models import Domain


@shared_task
def recheck_all_domains():
    """Daily: notice when a company's DNS records disappear or finally arrive."""
    for pk in Company.objects.filter(is_active=True).values_list("pk", flat=True):
        recheck_domains.delay(pk)


@shared_task
def check_ip_health():
    """Daily: is an address our emails come from on a spam list?"""
    blocklists.check_all()


@company_job
def recheck_domains(company):
    for domain in Domain.objects.select_related("server"):
        check_domain(domain)
