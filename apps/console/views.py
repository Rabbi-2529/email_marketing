from datetime import date, timedelta

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.accounts.services import password_link
from apps.accounts.views import invite_email
from apps.billing import checkouts, services
from apps.billing.access import TONES, WORKING, State, access_for
from apps.billing.models import (
    FEATURES,
    Checkout,
    Package,
    Payment,
    PaymentSetup,
    Subscription,
    SubscriptionEvent,
)
from apps.billing.usage import usage_table
from apps.branding.forms import ApplicationForm
from apps.branding.models import Application
from apps.branding.services import save_logo_form
from apps.campaigns.models import Recipient
from apps.companies.models import Company
from apps.core.cells import badge, company_link, day
from apps.core.dates import parse_day
from apps.core.tables import Column, TableView
from apps.core.templatetags.ui import money
from apps.core.tenancy import company_context
from apps.reports.build import report_on
from apps.reports.figures import Period
from apps.sending import system
from apps.sending.models import Hold, SendingServer

from . import forms
from .queries import companies_with_state, ending_soon
from .reports import companies, income
from .services import create_company, edit_company


def state_badge(state):
    return badge(State(state).label, TONES[State(state)])


def _income(first, last=None):
    paid = Payment.all_objects.filter(voided_at=None, paid_on__gte=first)
    if last:
        paid = paid.filter(paid_on__lte=last)
    return paid.aggregate(total=Sum("amount"))["total"] or 0


def _money_now():
    """What came in this month, last month and this year."""
    month = timezone.localdate().replace(day=1)
    end = month - timedelta(days=1)
    return {
        "month": month,
        "income": _income(month),
        "income_before": _income(end.replace(day=1), end),
        "income_year": _income(month.replace(month=1)),
    }


def _state_counts():
    counts = dict(companies_with_state().order_by().values_list("state").annotate(n=Count("pk")))
    return [(state, TONES[state], counts.get(state, 0)) for state in State]


def _setup(mail_ready):
    """[(what, is it done, where)]: what the service needs before companies can use it."""
    pay = PaymentSetup.current()
    return [
        (
            "A server that sends campaigns",
            SendingServer.objects.filter(is_active=True).exists(),
            reverse("console:servers"),
        ),
        ("A mailbox for forgotten passwords", mail_ready, reverse("console:mailbox")),
        ("A package to sell", Package.objects.exists(), reverse("console:packages")),
        (
            "A way for companies to pay",
            pay.is_online or bool(pay.manual),
            reverse("console:payment_setup"),
        ),
        ("Your own logo", bool(Application.current().logo), reverse("console:application")),
    ]


def home(request):
    today = timezone.localdate()
    period = Period.of({})
    states = _state_counts()
    busiest = companies(period)[:6]
    most = max((tally["sent"] for _, tally in busiest), default=0) or 1
    ending = list(ending_soon()[:6])
    for company in ending:
        company.days_left = (company.ends_on - today).days
    half_year = (today.replace(day=1) - timedelta(days=150)).replace(day=1)
    mail_ready = system.is_ready()
    return render(
        request,
        "console/home.html",
        {
            **_money_now(),
            "today": today,
            "states": [one for one in states if one[2]],
            "total": sum(count for _, _, count in states),
            "working": sum(count for state, _, count in states if state in WORKING),
            "ending": ending,
            "to_confirm": Checkout.all_objects.filter(status=Checkout.Status.CHECK).count(),
            "has_packages": Package.objects.exists(),
            "mail_ready": mail_ready,
            "setup": _setup(mail_ready),
            "report": report_on(Recipient.all_objects.all(), period),
            "money_chart": income(Period(half_year, today), "%b"),
            "payments": Payment.all_objects.filter(voided_at=None).select_related(
                "company", "package"
            )[:6],
            "busiest": [
                (company, tally, round(100 * tally["sent"] / most)) for company, tally in busiest
            ],
        },
    )


# --- Packages ---------------------------------------------------------------


def packages(request):
    counts = dict(
        Subscription.all_objects.order_by().values_list("package").annotate(n=Count("pk"))
    )
    rows = list(Package.objects.all())
    for package in rows:
        package.company_count = counts.get(package.pk, 0)
        package.features = [label for key, label in FEATURES.items() if getattr(package, key)]
    return render(request, "console/packages.html", {"packages": rows})


def package_edit(request, pk=None):
    package = get_object_or_404(Package, pk=pk) if pk else None
    form = forms.PackageForm(request.POST or None, instance=package)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"{saved} saved.")
        return redirect("console:packages")
    count = Subscription.all_objects.filter(package=package).count() if package else 0
    return render(
        request, "console/package_form.html", {"form": form, "package": package, "count": count}
    )


# --- Companies --------------------------------------------------------------


class CompaniesView(TableView):
    template_name = "console/companies.html"
    default_order = ("name", "pk")
    columns = (
        Column("Company", ("name",), ("name",)),
        Column("Package", ("package_name",), ("package_name",)),
        Column("Status", ("state",)),
        Column("Runs until", ("ends_on",)),
        Column("Joined", ("created_at",)),
    )

    def get_context(self):
        states = _state_counts()
        return {
            "states": states,
            "total": sum(count for _, _, count in states),
            "packages": Package.objects.all(),
        }

    def get_queryset(self):
        found = companies_with_state()
        if self.filter("state") in State:
            found = found.filter(state=self.filter("state"))
        if self.filter("package").isdecimal():
            found = found.filter(package_id=self.filter("package"))
        return found

    def row(self, company):
        return [
            company_link(company, reverse("console:company", args=[company.pk])),
            company.package_name or "None",
            state_badge(company.state),
            day(company.ends_on, "No end date" if company.subscription_id else ""),
            day(timezone.localtime(company.created_at)),
        ]


def tell_password(request, user):
    text = f"{user.email} can sign in with the password you set. Give it to them yourself."
    messages.success(request, text)


def company_add(request):
    form = forms.CompanyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        company, owner = create_company(form, request.user)
        if owner.is_invited:
            invite_email(request, owner)
        else:
            tell_password(request, owner)
        return redirect("console:company", company.pk)
    return render(
        request,
        "console/company_form.html",
        {"form": form, "has_packages": Package.objects.exists()},
    )


def company_detail(request, pk):
    company = get_object_or_404(Company, pk=pk)
    access = access_for(company)
    with company_context(company):
        context = {
            "company": company,
            "company_access": access,
            "usage": usage_table(company),
            "features": [
                (label, access.has(key), key in access.overrides) for key, label in FEATURES.items()
            ],
            "payments": list(Payment.objects.select_related("package")[:12]),
            "events": list(SubscriptionEvent.objects.select_related("by")[:15]),
            "hold": Hold.objects.filter(lifted_at=None).first(),
            "team": list(User.members.order_by("role", "email")[:50]),
        }
    for user in context["team"]:  # root can pass the link on, such as by WhatsApp
        if user.is_invited and user.is_active:
            user.link = request.build_absolute_uri(password_link(user))
    return render(request, "console/company.html", context)


def _company_form(request, pk, title, make_form, apply, done, button="Save", note=""):
    """One small form that changes one thing about a company."""
    company = get_object_or_404(Company, pk=pk)
    form = make_form(company, request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            apply(company, form)
        except services.BillingError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, done)
            return redirect("console:company", pk)
    return render(
        request,
        "console/form.html",
        {
            "company": company,
            "company_access": access_for(company),
            "form": form,
            "title": title,
            "button": button,
            "note": note,
        },
    )


def _needs_package(view):
    """Changing a package makes no sense before there is one."""

    def wrapper(request, pk):
        if access_for(get_object_or_404(Company, pk=pk)).subscription is None:
            return redirect("console:give_package", pk)
        return view(request, pk)

    return wrapper


def company_edit(request, pk):
    company = get_object_or_404(Company, pk=pk)
    form = forms.CompanyEditForm(request.POST or None, instance=company)
    if request.method == "POST" and form.is_valid():
        if person := edit_company(form, request.user):
            tell_password(request, person)
        else:
            messages.success(request, "Saved.")
        return redirect("console:company", pk)
    context = {
        "form": form,
        "company": company,
        "company_access": access_for(company),
        "title": "Edit company",
        "button": "Save",
    }
    return render(request, "console/form.html", context)


def give_package(request, pk):
    return _company_form(
        request,
        pk,
        "Give a package",
        lambda company, data: forms.GivePackageForm(data),
        lambda company, form: services.give_package(company, **form.cleaned_data, by=request.user),
        "Package given.",
        "Give package",
    )


@_needs_package
def change_package(request, pk):
    return _company_form(
        request,
        pk,
        "Change package",
        lambda company, data: forms.ChangePackageForm(
            data, initial={"package": access_for(company).subscription.package}
        ),
        lambda company, form: services.change_package(
            company, **form.cleaned_data, by=request.user
        ),
        "Package changed.",
        "Change package",
    )


@_needs_package
def change_dates(request, pk):
    def make(company, data):
        subscription = access_for(company).subscription
        return forms.DatesForm(
            data, initial={"ends_on": subscription.ends_on, "is_trial": subscription.is_trial}
        )

    return _company_form(
        request,
        pk,
        "Change dates",
        make,
        lambda company, form: services.set_end_date(company, **form.cleaned_data, by=request.user),
        "Dates saved.",
    )


@_needs_package
def add_payment(request, pk):
    def make(company, data):
        package = access_for(company).subscription.package
        initial = {
            "amount": package.price,
            "months": package.months,
            "paid_on": timezone.localdate(),
        }
        return forms.PaymentForm(data, initial=initial)

    company = get_object_or_404(Company, pk=pk)
    start, _ = services.next_period(company, 1)
    return _company_form(
        request,
        pk,
        "Record a payment",
        make,
        lambda company, form: services.record_payment(
            company, **form.cleaned_data, by=request.user
        ),
        "Payment recorded and package extended.",
        "Record payment",
        f"The new period starts on {day(start)}.",
    )


@_needs_package
def change_limits(request, pk):
    return _company_form(
        request,
        pk,
        "Limits for this company only",
        lambda company, data: forms.OverridesForm(data, access=access_for(company)),
        lambda company, form: services.set_overrides(company, form.values, by=request.user),
        "Limits saved.",
    )


def suspend(request, pk):
    return _company_form(
        request,
        pk,
        "Suspend this company",
        lambda company, data: forms.ReasonForm(data),
        lambda company, form: services.set_suspended(
            company, True, reason=form.cleaned_data["reason"], by=request.user
        ),
        "Company suspended.",
        "Suspend",
        "Its team is shut out at once. Nothing is deleted, and you can switch it back on.",
    )


@require_POST
def reactivate(request, pk):
    company = get_object_or_404(Company, pk=pk)
    services.set_suspended(company, False, by=request.user)
    messages.success(request, "Company switched back on.")
    return redirect("console:company", pk)


@require_POST
def release(request, pk):
    """Let a company send again after bounces or spam reports stopped it."""
    company = get_object_or_404(Company, pk=pk)
    with company_context(company), transaction.atomic():
        if Hold.objects.filter(lifted_at=None).update(lifted_at=timezone.now()):
            SubscriptionEvent.objects.create(text="Sending allowed again.", by=request.user)
    messages.success(request, "This company can send again. Its paused campaigns stay paused.")
    return redirect("console:company", pk)


@require_POST
def invite_again(request, pk, user_pk):
    user = get_object_or_404(User, pk=user_pk, company=pk, is_active=True)
    if user.is_invited:
        invite_email(request, user)
    return redirect("console:company", pk)


# --- Payments ---------------------------------------------------------------


class PaymentsView(TableView):
    template_name = "console/payments.html"
    columns = (
        Column("Payment", ("pk",)),
        Column("Company", ("company__name",), ("company__name",)),
        Column("Package", ("package__name",)),
        Column("Amount", ("amount",)),
        Column("Method", ("method",), ("reference",)),
        Column("Covers", ("covers_to",)),
        Column(""),
    )

    def get_context(self):
        waiting = Checkout.all_objects.filter(status=Checkout.Status.CHECK)
        return {
            **_money_now(),
            "methods": Payment.Method.choices,
            "waiting": waiting.select_related("company", "package", "by"),
        }

    def get_queryset(self):
        payments = Payment.all_objects.select_related("company", "package")
        if self.filter("method"):
            payments = payments.filter(method=self.filter("method"))
        for name, lookup in (("from", "paid_on__gte"), ("to", "paid_on__lte")):
            try:
                payments = payments.filter(**{lookup: date.fromisoformat(self.filter(name))})
            except ValueError:
                pass
        return payments

    def row(self, payment):
        return [
            format_html(
                '<strong>{}</strong><span class="sub">{}</span>',
                payment.number,
                day(payment.paid_on),
            ),
            company_link(payment.company, reverse("console:company", args=[payment.company_id])),
            payment.package.name,
            money(payment.amount),
            format_html(
                '{}<span class="sub">{}</span>', payment.get_method_display(), payment.reference
            ),
            f"{day(payment.covers_from)} to {day(payment.covers_to)}",
            badge("Voided", "bad")
            if payment.voided_at
            else format_html(
                '<a class="btn btn-small" href="{}">Void</a>',
                reverse("console:void_payment", args=[payment.pk]),
            ),
        ]


def payment_setup(request):
    """How companies pay by themselves."""
    form = forms.PaymentSetupForm(request.POST or None, instance=PaymentSetup.current())
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saved.")
        return redirect("console:payments")
    return render(request, "console/payment_setup.html", {"form": form})


@require_POST
def answer_checkout(request, pk):
    """Root looked in the bank or bKash account: the money is there, or it is not."""
    checkout = get_object_or_404(
        Checkout.all_objects.select_related("company", "package"),
        pk=pk, status=Checkout.Status.CHECK,
    )  # fmt: skip
    if request.POST.get("answer") == "yes":
        try:
            checkouts.settle(checkout.company, checkout, note=checkout.note, by=request.user)
        except services.BillingError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Confirmed. {checkout.company} goes on.")
    else:
        checkouts.refuse(checkout.company, checkout, "We could not find this payment.")
        messages.success(request, "Declined.")
    return redirect("console:payments")


def void_payment(request, pk):
    payment = get_object_or_404(Payment.all_objects, pk=pk)
    return _company_form(
        request,
        payment.company_id,
        f"Void {payment.number}",
        lambda company, data: forms.ReasonForm(data),
        lambda company, form: services.void_payment(
            company, payment, reason=form.cleaned_data["reason"], by=request.user
        ),
        "Payment voided. Check the end date below.",
        "Void payment",
        "It stops counting as income. The package dates do not change by themselves.",
    )


# --- Calendar ---------------------------------------------------------------


def calendar(request):
    """Renewals. FullCalendar asks the same address for each month it shows."""
    if "start" not in request.GET:
        return render(request, "console/calendar.html")
    start, end = (parse_day(request.GET.get(name)) for name in ("start", "end"))
    if not start or not end or not timedelta(0) <= end - start <= timedelta(days=62):
        return JsonResponse({"error": "Bad dates"}, status=400)
    events = [
        {
            "title": company.name,
            "start": company.ends_on.isoformat(),
            "url": reverse("console:company", args=[company.pk]),
            "classNames": [f"event-{TONES[State(company.state)]}"],
            "extendedProps": {"kind": f"{State(company.state).label}: last day"},
        }
        for company in companies_with_state().filter(ends_on__gte=start, ends_on__lt=end)[:500]
    ]
    payments = Payment.all_objects.filter(
        voided_at=None, paid_on__gte=start, paid_on__lt=end
    ).select_related("company")[:500]
    events += [
        {
            "title": f"{money(payment.amount)} {payment.company.name}",
            "start": payment.paid_on.isoformat(),
            "url": reverse("console:company", args=[payment.company_id]),
            "classNames": ["event-paid"],
            "extendedProps": {"kind": "Payment received"},
        }
        for payment in payments
    ]
    return JsonResponse(events, safe=False)


def application(request):
    """The name and logo of the whole service."""
    current = Application.current()
    old_logo = current.logo.name
    form = ApplicationForm(request.POST or None, request.FILES or None, instance=current)
    if request.method == "POST" and form.is_valid():
        save_logo_form(form, old_logo)
        messages.success(request, "Saved.")
        return redirect("console:application")
    return render(request, "console/application.html", {"form": form, "has_logo": bool(old_logo)})
