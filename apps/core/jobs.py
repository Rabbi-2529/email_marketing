"""Background jobs that belong to one company."""

from functools import wraps

from celery import shared_task

from apps.companies.models import Company

from .tenancy import company_context


def companies_with(model, **filters):
    """Ids of the companies that have such rows, so a timer only wakes those with work."""
    rows = model.all_objects.filter(**filters)
    return list(rows.order_by("company_id").values_list("company_id", flat=True).distinct())


def company_job(function):
    """A Celery task whose first argument is a company id. It runs as that company.

    Jobs may be delivered twice after a crash, so each one must be safe to repeat.
    """

    @shared_task(name=f"{function.__module__}.{function.__name__}", acks_late=True)
    @wraps(function)
    def run(company_id, *args):
        company = Company.objects.filter(pk=company_id).first()
        if company is None:
            return None
        with company_context(company):
            return function(company, *args)

    return run
