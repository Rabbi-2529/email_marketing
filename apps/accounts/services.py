from datetime import timedelta

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import get_connection, send_mail
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.branding.services import product_name
from apps.core.limits import too_often
from apps.core.net import client_ip

from .models import LoginActivity, User


def record_login(request, email, success):
    email = User.clean_email(email)[:254]
    user = User.objects.filter(email=email).first()
    LoginActivity.objects.create(
        email=email,
        user=user,
        company=user.company if user else None,
        success=success,
        ip=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
    )


def login_is_blocked(request, email):
    """Too many recent failures from this address, for this email or overall.

    Counting per address means a stranger cannot lock someone out of their own account.
    """
    recent = LoginActivity.objects.filter(
        ip=client_ip(request),
        success=False,
        created_at__gte=timezone.now() - timedelta(minutes=settings.LOGIN_WINDOW_MINUTES),
    )
    if recent.count() >= settings.LOGIN_MAX_FAILS_PER_IP:
        return True
    mine = recent.filter(email=User.clean_email(email))
    last_success = (
        LoginActivity.objects.filter(
            ip=client_ip(request), email=User.clean_email(email), success=True
        )
        .values_list("pk", flat=True)
        .first()
    )
    if last_success:
        mine = mine.filter(pk__gt=last_success)
    return mine.count() >= settings.LOGIN_MAX_FAILS_PER_EMAIL


def password_link(user):
    """The path of the page where they choose their password."""
    code = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return reverse("accounts:password_reset_confirm", args=[code, token])


class TooManyInvitations(Exception):
    pass


def send_invitation(request, user):
    """Email a link for choosing the first password."""
    if not request.user.is_root:
        day = 24 * 3600
        busy = too_often(f"invites:{user.company_id}", settings.INVITES_A_DAY, day)
        if too_often(f"invite-to:{user.email}", 3, day) or busy:
            raise TooManyInvitations
    link = request.build_absolute_uri(password_link(user))
    context = {
        "user": user,
        "company": user.company,
        "invited_by": request.user,
        "link": link,
        "product_name": product_name(),
        "days": settings.PASSWORD_RESET_TIMEOUT // 86400,
    }
    company = " ".join(user.company.name.split())  # a line break would break the header
    send_mail(
        f"Join {company} on {product_name()}",
        render_to_string("accounts/email/invitation.txt", context),
        None,
        [user.email],
        connection=get_connection(purpose="invitations"),
    )
