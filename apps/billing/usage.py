"""How much of each limit is used, and the one place that refuses to go over it."""

from django.apps import apps

from apps.accounts.models import User
from apps.companies.models import Company
from apps.contacts.models import Contact
from apps.core.tenancy import company_context
from apps.sending.models import Domain, MonthlyEmails

from .access import LimitReached, access_for, forget_access
from .models import LIMITS

# Each phase adds its own counter here. Limits without one are not in use yet.
COUNTERS = {
    "users": lambda: User.members.filter(is_active=True).count(),
    "contacts": lambda: Contact.objects.count(),
    "domains": lambda: Domain.objects.count(),
    "automations": lambda: apps.get_model("automations", "Automation").objects.count(),
    "emails": lambda: (
        MonthlyEmails.objects.filter(month=MonthlyEmails.this_month())
        .values_list("count", flat=True)
        .first()
        or 0
    ),
}


def used(company, key):
    with company_context(company):
        return COUNTERS[key]()


def room(company, key):
    """How many more fit, or None for unlimited."""
    limit = access_for(company).limit(key)
    return None if limit is None else max(limit - used(company, key), 0)


def require_room(company, key, adding=1):
    """Call inside a transaction, before adding. Locks the company, so two people adding
    the last one at the same moment cannot both succeed."""
    Company.objects.select_for_update().get(pk=company.pk)
    forget_access(company)
    left = room(company, key)
    if left is not None and left < adding:
        limit = access_for(company).limit(key)
        fix = "Ask" if key == "emails" else "Remove some, or ask"
        raise LimitReached(
            f"Your package allows {limit:,} {LIMITS[key].lower()}. {fix} for a bigger package."
        )


def usage_table(company):
    access = access_for(company)
    rows = []
    for key, label in LIMITS.items():
        limit = access.limit(key)
        count = used(company, key) if key in COUNTERS else None
        percent = min(round(100 * count / limit), 100) if count is not None and limit else None
        rows.append(
            {
                "key": key,
                "label": label,
                "limit": limit,
                "used": count,
                "percent": percent,
                "full": limit is not None and count is not None and count >= limit,
                "changed": key in access.overrides,
            }
        )
    return rows
