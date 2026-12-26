"""The only code that changes a subscription. Every change is written to its history."""

import calendar
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import ROUND_DOWN, Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.companies.models import Company
from apps.core.tenancy import company_context

from .access import State, access_for, forget_access
from .models import (
    FEATURES,
    LIMITS,
    LimitOverride,
    Package,
    Payment,
    Subscription,
    SubscriptionEvent,
)


class BillingError(Exception):
    """The message is written for root."""


def add_months(day, months):
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


@contextmanager
def _change(company):
    """Work on one company's subscription in a transaction, with the company locked."""
    try:
        with transaction.atomic(), company_context(company):
            Company.objects.select_for_update().get(pk=company.pk)
            forget_access(company)
            yield
    finally:
        forget_access(company)


def _log(text, by):
    SubscriptionEvent.objects.create(text=text[:300], by=by)


def _current():
    subscription = Subscription.objects.select_related("package").first()
    if subscription is None:
        raise BillingError("Give this company a package first.")
    return subscription


def _until(day):
    return f"until {day:%d %b %Y}" if day else "with no end date"


def give_package(company, package, *, is_trial, ends_on, by=None):
    """The first package, or a full reset of what the company has."""
    if package.status == Package.Status.RETIRED:
        raise BillingError(f"{package} is retired.")
    with _change(company):
        subscription = Subscription.objects.first() or Subscription()
        subscription.package = package
        subscription.copy_limits_from(package)
        subscription.is_trial = is_trial
        subscription.starts_on = timezone.localdate()
        subscription.ends_on = ends_on
        subscription.save()
        kind = "trial" if is_trial else "package"
        _log(f"{package} {kind} given {_until(ends_on)}", by)
    return subscription


def change_package(company, package, *, by=None):
    """Takes effect now. The end date stays the same."""
    if package.status == Package.Status.RETIRED:
        raise BillingError(f"{package} is retired.")
    with _change(company):
        subscription = _current()
        old = subscription.package
        subscription.package = package
        subscription.copy_limits_from(package)
        subscription.save()
        _log(f"Package changed from {old} to {package}", by)
    return subscription


def set_end_date(company, *, ends_on, is_trial, by=None):
    with _change(company):
        subscription = _current()
        subscription.ends_on = ends_on
        subscription.is_trial = is_trial
        subscription.save()
        _log(f"{'Trial' if is_trial else 'Package'} set to run {_until(ends_on)}", by)
    return subscription


def next_period(company, months):
    """The dates a payment made today would cover.

    Paying early or in the grace period carries on from the old end date. After a trial or
    an expired package, the new period starts today.
    """
    access = access_for(company)
    today = timezone.localdate()
    start = today
    subscription = access.subscription
    if subscription and subscription.ends_on and not subscription.is_trial:
        if (today - subscription.ends_on).days <= 0 or access.state == State.GRACE:
            start = subscription.ends_on + timedelta(days=1)
    return start, add_months(start, months) - timedelta(days=1)


def credit_left():
    """What the unused part of paid periods is worth. Needs the company's context."""
    today, left = timezone.localdate(), Decimal(0)
    for payment in Payment.objects.filter(voided_at=None, is_used_up=False, covers_to__gte=today):
        whole = (payment.covers_to - payment.covers_from).days + 1
        unused = (payment.covers_to - max(payment.covers_from, today)).days
        left += (payment.amount + payment.credit) * unused / whole
    return left.quantize(Decimal("0.01"), ROUND_DOWN)


def quote(company, package):
    """The dates a payment for `package` would cover now."""
    access = access_for(company)
    subscription = access.subscription
    if subscription is None or subscription.package_id == package.pk or subscription.is_trial:
        return next_period(company, package.months)
    with company_context(company):
        left = credit_left()
    start = timezone.localdate()
    end = add_months(start, package.months)
    extra = int(left * (end - start).days / package.price) if package.price else 0
    return start, end + timedelta(days=extra - 1)


def record_payment(
    company, *, amount, method, paid_on, months, reference="", note="", by=None, package=None
):
    """Record money received and extend the package, or move to another `package`."""
    with _change(company):
        subscription = _current()
        moves = package is not None and package.pk != subscription.package_id
        if subscription.ends_on is None and not subscription.is_trial and not moves:
            raise BillingError("This package has no end date, so there is nothing to extend.")
        start, end = quote(company, package) if moves else next_period(company, months)
        credit = 0
        if moves:
            _log(f"Package changed from {subscription.package} to {package}", by)
            credit = credit_left()
            Payment.objects.filter(is_used_up=False).update(is_used_up=True)
            subscription.package = package
        try:
            with transaction.atomic():
                payment = Payment.objects.create(
                    package=subscription.package,
                    amount=amount,
                    credit=credit,
                    method=method,
                    reference=reference.strip(),
                    paid_on=paid_on,
                    covers_from=start,
                    covers_to=end,
                    note=note,
                    recorded_by=by,
                )
        except IntegrityError as error:
            raise BillingError("This transaction number is already recorded.") from error
        # A new period starts, so the package as it is sold today applies.
        subscription.copy_limits_from(subscription.package)
        subscription.is_trial = False
        subscription.starts_on = start
        subscription.ends_on = end
        subscription.save()
        _log(f"{payment.number}: {amount} received, runs {_until(end)}", by)
    return payment


def void_payment(company, payment, *, reason, by=None):
    """Mark a payment as wrong. Dates are left alone, for root to correct if needed."""
    with _change(company):
        payment = Payment.objects.get(pk=payment.pk)
        if payment.voided_at:
            raise BillingError("This payment is already voided.")
        payment.voided_at = timezone.now()
        payment.void_reason = reason
        payment.save()
        _log(f"{payment.number} voided: {reason}", by)
    return payment


def set_suspended(company, suspended, *, reason="", by=None):
    with _change(company):
        company.is_active = not suspended
        company.save(update_fields=["is_active", "updated_at"])
        text = "Suspended" if suspended else "Switched back on"
        _log(f"{text}: {reason}" if reason else text, by)


def set_overrides(company, values, *, by=None):
    """`values` holds only the limits that differ from the package. None is unlimited."""
    labels = {**LIMITS, **FEATURES}
    with _change(company):
        old = dict(LimitOverride.objects.values_list("key", "value"))
        if old == values:
            return
        LimitOverride.objects.all().delete()
        LimitOverride.objects.bulk_create(
            [LimitOverride(key=key, value=value) for key, value in values.items()]
        )
        text = ", ".join(f"{labels[key]} {_say(key, value)}" for key, value in values.items())
        _log(f"Own limits: {text}" if text else "Own limits removed", by)


def _say(key, value):
    if key in FEATURES:
        return "on" if value else "off"
    return "unlimited" if value is None else f"{value:,}"
