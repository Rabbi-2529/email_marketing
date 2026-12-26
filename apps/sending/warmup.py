"""New domains start small. An inbox that suddenly gets thousands of emails from an unknown
domain puts them in spam."""

from django.db.models import F
from django.utils import timezone

from .models import DailyEmails

# The most campaign emails on a domain's first day of sending, its second, and so on.
STEPS = (500, 1000, 2500, 5000, 10000, 20000, 50000)


def left_today(domain):
    """How many more campaign emails today, or None for no limit."""
    if not domain.server.warm_up:
        return None
    today = timezone.localdate()
    days = DailyEmails.objects.filter(domain=domain, day__lt=today, count__gt=0).count()
    if days >= len(STEPS):
        return None
    sent = DailyEmails.objects.filter(domain=domain, day=today).values_list("count", flat=True)
    return max(STEPS[days] - (sent.first() or 0), 0)


def count_today(domain, number):
    row, _ = DailyEmails.objects.get_or_create(domain=domain, day=timezone.localdate())
    DailyEmails.objects.filter(pk=row.pk).update(count=F("count") + number)


def give_back_today(domain_id, number):
    DailyEmails.objects.filter(
        domain_id=domain_id, day=timezone.localdate(), count__gte=number
    ).update(count=F("count") - number)
