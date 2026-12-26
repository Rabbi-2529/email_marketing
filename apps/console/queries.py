"""Reads across companies. Only the root console may do this."""

from datetime import timedelta

from django.conf import settings
from django.db.models import Case, CharField, F, OuterRef, Q, Subquery, Value, When
from django.utils import timezone

from apps.billing.access import State
from apps.billing.models import Subscription
from apps.companies.models import Company


def companies_with_state():
    """Every company with its state worked out in the database.

    Must agree with `apps.billing.access.state_of`; a test compares the two.
    """
    today = timezone.localdate()
    mine = Subscription.all_objects.filter(company=OuterRef("pk"))
    running = Q(ends_on=None) | Q(ends_on__gte=today)
    in_grace = Q(ends_on__gte=today - timedelta(days=settings.GRACE_DAYS), is_trial=False)
    return Company.objects.annotate(
        subscription_id=Subquery(mine.values("pk")),
        ends_on=Subquery(mine.values("ends_on")),
        is_trial=Subquery(mine.values("is_trial")),
        package_id=Subquery(mine.values("package_id")),
        package_name=Subquery(mine.values("package__name")),
    ).annotate(
        state=Case(
            When(is_active=False, then=Value(State.SUSPENDED)),
            When(subscription_id=None, then=Value(State.NONE)),
            When(running & Q(is_trial=True), then=Value(State.TRIAL)),
            When(running, then=Value(State.ACTIVE)),
            When(in_grace, then=Value(State.GRACE)),
            default=Value(State.EXPIRED),
            output_field=CharField(),
        )
    )


def ending_soon(days=14):
    today = timezone.localdate()
    return (
        companies_with_state()
        .filter(
            state__in=[State.TRIAL, State.ACTIVE, State.GRACE],
            ends_on__lte=today + timedelta(days=days),
        )
        .order_by(F("ends_on"))
    )
