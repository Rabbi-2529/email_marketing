from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.core import signing
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext
from django.views.decorators.cache import cache_control
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET

from apps.billing.checkouts import on_sale
from apps.branding.models import Branding
from apps.companies.models import Company
from apps.core.net import client_ip
from apps.core.tenancy import company_context
from apps.templates_lib.details import sample_values
from apps.templates_lib.render import Look, compile_email
from apps.templates_lib.services import Draft
from apps.templates_lib.starters import starter
from apps.templates_lib.views import email_page

from . import services
from .forms import PasswordForm, SignupForm

# The emails on the front page, each in the colours of another shop.
EXAMPLES = {
    "offer": ("Nakshi Craft", "postal", "Offer"),
    "welcome": ("Green Basket", "lagoon", "Welcome"),
    "festival": ("Rupali Jewels", "plum", "Festival greeting"),
    "launch": ("Dhaka Gadgets", "graphite", "Product launch"),
    "event": ("Boi Mela", "orchard", "Event invitation"),
    "newsletter": ("Tea Garden", "lagoon", "Newsletter"),
}


def _page(request, name, **context):
    request.company = None  # these pages wear our colours, not those of who is signed in
    context["is_open"] = settings.SIGNUP_OPEN
    return render(request, f"website/{name}.html", context)


def home(request):
    return _page(
        request,
        "home",
        packages=on_sale(),
        examples=[(kind, label) for kind, (_, _, label) in EXAMPLES.items()],
        trial_days=settings.TRIAL_DAYS,
        trial_emails=settings.TRIAL_EMAILS,
    )


def rules(request):
    return _page(request, "rules")


@require_GET
@xframe_options_sameorigin
@cache_control(public=True, max_age=3600)
def example(request, kind):
    """A real email from the editor, for an invented shop."""
    if kind not in EXAMPLES:
        raise Http404
    shop, palette, _ = EXAMPLES[kind]
    subject, preheader, design = starter(kind)
    company = Company(name=shop)
    # Outside any company: a visitor may be signed in, and their logo is not for the public.
    with company_context(None):
        draft = Draft(company, design, subject, preheader)
        look = Look.of(company, Branding(palette=palette), draft.design["settings"])
        email = compile_email(
            draft.design,
            subject=draft.subject,
            preheader=draft.preheader,
            look=look,
            pictures={},
            dark=False,
        )
        html = email.fill(sample_values(company))[1]
    return email_page(html)


def signup(request):
    if request.user.is_authenticated:
        return redirect("core:start")
    if not settings.SIGNUP_OPEN or not on_sale().exists():
        return _page(request, "closed")
    chosen = request.GET.get("package", "")
    form = SignupForm(
        request.POST or None, initial={"package": chosen if chosen.isdecimal() else None}
    )
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        if services.too_many(client_ip(request), email):
            form.add_error(None, "Too many tries. Please wait an hour.")
        else:
            if not form.is_robot:
                try:
                    services.send_link(form.cleaned_data)
                except OSError:
                    form.add_error(None, "The email could not be sent. Please try again later.")
                    return _page(request, "signup", form=form)
            return _page(request, "sent", email=email)
    return _page(request, "signup", form=form)


def confirm(request, token):
    try:
        data = services.read(token)
    except signing.BadSignature:
        return _page(request, "expired")
    form = PasswordForm(request.POST or None, person=data)
    if request.method == "POST" and form.is_valid():
        try:
            user = services.open_account(data, form.cleaned_data["password"])
        except services.LinkUsed:
            messages.info(request, gettext("This link was used already. Please sign in."))
            return redirect("accounts:login")
        login(request, user)
        messages.success(
            request, gettext("Welcome! Follow the steps below to send your first email.")
        )
        return redirect("core:start")
    return _page(request, "confirm", form=form, data=data)
