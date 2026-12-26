"""A company paying by itself."""

import secrets

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.companies.models import Company
from apps.core.tenancy import company_context

from . import gateway
from .access import access_for
from .models import Checkout, Package, PaymentSetup
from .services import BillingError, record_payment

Status = Checkout.Status


def on_sale():
    return Package.objects.filter(status=Package.Status.PUBLIC)


def for_sale_to(company):
    """The public packages, and the one they have now even if it is hidden from others."""
    access = access_for(company)
    current = access.subscription.package_id if access.subscription else None
    S = Package.Status
    return Package.objects.filter(
        Q(status=S.PUBLIC) | Q(pk=current) & ~Q(status=S.RETIRED), price__gt=0
    )


def open_checkout(company, package, by, method, **values):
    return Checkout.objects.create(
        # The company is in it, so a notice from the gateway finds its way home.
        number=f"EM{company.pk}-{secrets.token_hex(8)}",
        package=package,
        amount=package.price,
        months=package.months,
        method=method,
        by=by,
        **values,
    )


def company_of(number):
    """The company a payment number belongs to, or None."""
    ident = number.removeprefix("EM").partition("-")[0]
    if not number.startswith("EM") or not ident.isdecimal() or len(ident) > 18:
        return None
    return Company.objects.filter(pk=ident).first()


def ask_gateway(company, number):
    """Find out whether it was paid, and act on it. Safe to call as often as you like."""
    with company_context(company):
        checkout = Checkout.objects.select_related("package").filter(number=number).first()
        if checkout is None or checkout.status in (Status.PAID, Status.CHECK):
            return checkout
        found = gateway.find(PaymentSetup.current(), checkout)
        if found is None:
            return checkout
        result, note = found
        if result == "paid":
            return settle(company, checkout, note=note)
        Checkout.objects.filter(pk=checkout.pk).exclude(status=Status.PAID).update(
            status=Status.CHECK, note=note[:300]
        )
        checkout.refresh_from_db()
        return checkout


def settle(company, checkout, *, note="", by=None):
    """The money is there: extend the package. Only the first call does anything."""
    with transaction.atomic(), company_context(company):
        Company.objects.select_for_update().get(pk=company.pk)
        checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)
        if checkout.status == Status.PAID:
            return checkout
        try:
            with transaction.atomic():
                checkout.payment = record_payment(
                    company,
                    package=checkout.package,
                    amount=checkout.amount,
                    months=checkout.months,
                    method=checkout.method,
                    reference=checkout.reference or checkout.number,
                    paid_on=timezone.localdate(),
                    note=note[:200],
                    by=by,
                )
        except BillingError as error:
            if by:
                raise  # root sees it at once
            checkout.status, checkout.note = Status.CHECK, f"Paid, but: {error}"[:300]
        else:
            checkout.status, checkout.note = Status.PAID, note[:300]
        checkout.save()
        return checkout


def refuse(company, checkout, reason):
    with company_context(company):
        return (
            Checkout.objects.filter(pk=checkout.pk)
            .exclude(status=Status.PAID)
            .update(status=Status.CLOSED, note=reason[:300])
        )
