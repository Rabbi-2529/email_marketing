"""Opening an account without root.

Nothing is stored before the link in the email is used, so made-up addresses leave nothing
behind. The link itself carries what was typed, signed by us.
"""

from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.billing.checkouts import on_sale
from apps.billing.models import Subscription
from apps.billing.services import give_package
from apps.companies.models import Company
from apps.console.forms import free_slug
from apps.core.tenancy import company_context

SALT = "website.signup"
VALID_FOR = timedelta(days=3)
PER_ADDRESS, PER_EMAIL = 10, 3  # tries an hour


class LinkUsed(Exception):
    pass


def too_many(ip, email):
    """Counts this try too. Keeps us from being used to flood somebody's inbox."""
    full = False
    for key, most in ((f"signup-ip:{ip}", PER_ADDRESS), (f"signup-to:{email}", PER_EMAIL)):
        cache.add(key, 0, 3600)
        full = cache.incr(key) > most or full
    return full


def send_link(data):
    """The page says the same either way, so nobody learns who has an account."""
    if User.objects.filter(email=data["email"]).exists():
        template = "website/email/known.txt"
        subject = gettext("You already have an account")
        link = settings.SITE_URL + reverse("accounts:login")
    else:
        token = signing.dumps(
            {**{n: data[n] for n in ("company", "name", "email")}, "package": data["package"].pk},
            salt=SALT, compress=True,
        )  # fmt: skip
        template = "website/email/confirm.txt"
        subject = gettext("Finish your account")
        link = settings.SITE_URL + reverse("website:confirm", args=[token])
    context = {"name": data["name"], "link": link, "product_name": settings.PRODUCT_NAME}
    text = render_to_string(template, context)
    send_mail(f"{subject} | {settings.PRODUCT_NAME}", text, None, [data["email"]])


def read(token):
    """What was typed. Raises BadSignature when the link is wrong or too old."""
    return signing.loads(token, salt=SALT, max_age=VALID_FOR)


def open_account(data, password):
    """The company, its owner and its trial, all or nothing."""
    if User.objects.filter(email=data["email"]).exists():
        raise LinkUsed
    package = on_sale().filter(pk=data["package"]).first() or on_sale().first()
    if package is None:
        raise LinkUsed
    is_trial = package.price > 0
    today = timezone.localdate()
    try:
        with transaction.atomic():
            company = Company.objects.create(name=data["company"], slug=free_slug(data["company"]))
            give_package(
                company, package, is_trial=is_trial,
                ends_on=today + timedelta(days=settings.TRIAL_DAYS - 1) if is_trial else None,
            )  # fmt: skip
            if is_trial:
                with company_context(company):
                    trial = Subscription.objects.get()
                    most = settings.TRIAL_EMAILS
                    trial.emails = most if trial.emails is None else min(trial.emails, most)
                    trial.save()
            return User.objects.create_user(
                data["email"], password, company=company, role=Role.OWNER, full_name=data["name"]
            )
    except IntegrityError:  # the link was pressed twice at the same moment
        raise LinkUsed from None
