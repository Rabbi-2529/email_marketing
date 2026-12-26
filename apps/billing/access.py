"""What a company may do right now: its state, limits and features.

The state is always worked out from the dates, never stored, so nothing has to run at
midnight for a subscription to end on time.
"""

from dataclasses import dataclass, field
from datetime import date

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.tenancy import company_context

from .models import FEATURES, LIMITS, LimitOverride, Subscription


class State(models.TextChoices):
    TRIAL = "trial", "Trial"
    ACTIVE = "active", "Active"
    GRACE = "grace", "Payment due"
    EXPIRED = "expired", "Expired"
    SUSPENDED = "suspended", "Suspended"
    NONE = "none", "No package"


WORKING = {State.TRIAL, State.ACTIVE, State.GRACE}
TONES = {
    State.TRIAL: "info",
    State.ACTIVE: "ok",
    State.GRACE: "warn",
    State.EXPIRED: "bad",
    State.SUSPENDED: "bad",
    State.NONE: "bad",
}


class LimitReached(Exception):
    """The message is written for the person using the panel."""


@dataclass
class Access:
    state: State
    subscription: Subscription | None = None
    overrides: dict = field(default_factory=dict)
    today: date | None = None

    @property
    def can_write(self):
        return self.state in WORKING

    @property
    def tone(self):
        return TONES[self.state]

    @property
    def days_left(self):
        """Days until the period ends, today included. None if it never ends."""
        if self.subscription is None or self.subscription.ends_on is None:
            return None
        return (self.subscription.ends_on - self.today).days + 1

    @property
    def grace_days_left(self):
        return self.days_left + settings.GRACE_DAYS if self.state == State.GRACE else None

    def limit(self, key):
        """The number allowed, or None for unlimited. No subscription allows nothing."""
        if key not in LIMITS:
            raise KeyError(key)
        if key in self.overrides:
            return self.overrides[key]
        return getattr(self.subscription, key) if self.subscription else 0

    def has(self, feature):
        if feature not in FEATURES:
            raise KeyError(feature)
        if feature in self.overrides:
            return bool(self.overrides[feature])
        return bool(self.subscription and getattr(self.subscription, feature))


def state_of(is_active, subscription, today):
    if not is_active:
        return State.SUSPENDED
    if subscription is None:
        return State.NONE
    ends_on = subscription.ends_on
    if ends_on is None or today <= ends_on:
        return State.TRIAL if subscription.is_trial else State.ACTIVE
    if not subscription.is_trial and (today - ends_on).days <= settings.GRACE_DAYS:
        return State.GRACE
    return State.EXPIRED


def access_for(company):
    """Worked out once per company object, which lives for one request or job step."""
    cached = getattr(company, "_access", None)
    if cached is not None:
        return cached
    with company_context(company):
        subscription = Subscription.objects.select_related("package").first()
        overrides = dict(LimitOverride.objects.values_list("key", "value"))
    today = timezone.localdate()
    company._access = Access(
        state_of(company.is_active, subscription, today), subscription, overrides, today
    )
    return company._access


def forget_access(company):
    company._access = None
