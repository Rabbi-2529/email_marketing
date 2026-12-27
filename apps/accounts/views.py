import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.billing.access import LimitReached
from apps.billing.usage import require_room
from apps.companies.models import Company
from apps.core.cells import badge, when
from apps.core.limits import too_often
from apps.core.net import client_ip
from apps.core.tables import Column, TableView
from apps.sending.system import is_ready

from .forms import InviteForm, LoginForm, MemberForm, ProfileForm, ResetForm
from .models import LoginActivity, User
from .permissions import ROLE_HELP, Role
from .services import TooManyInvitations, send_invitation

logger = logging.getLogger(__name__)


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    form_class = LoginForm
    redirect_authenticated_user = True


class PasswordResetView(auth_views.PasswordResetView):
    form_class = ResetForm
    template_name = "accounts/password_reset.html"
    email_template_name = "accounts/email/password_reset.txt"
    subject_template_name = "accounts/email/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")

    def form_valid(self, form):
        email = User.clean_email(form.cleaned_data["email"])
        busy = too_often(f"reset-ip:{client_ip(self.request)}", settings.RESETS_PER_IP)
        if too_often(f"reset-to:{email}", settings.RESETS_PER_EMAIL) or busy:
            return redirect(self.success_url)  # the same page, so it tells nothing
        return super().form_valid(form)


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:login")

    def form_valid(self, form):
        messages.success(self.request, "Password saved. You can sign in now.")
        return super().form_valid(form)


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:profile")

    def form_valid(self, form):
        messages.success(self.request, "Password changed.")
        return super().form_valid(form)


def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile saved.")
        return redirect("accounts:profile")
    return render(request, "accounts/profile.html", {"form": form})


@require_POST
def set_theme(request):
    """The sun and moon button."""
    theme = request.POST.get("theme")
    if theme not in ("light", "dark"):
        return HttpResponseBadRequest()
    request.user.theme = theme
    request.user.save(update_fields=["theme"])
    return HttpResponse(status=204)


class TeamView(TableView):
    template_name = "accounts/team.html"
    default_order = ("full_name", "pk")
    columns = (
        Column("Name", ("full_name",), ("full_name", "email")),
        Column("Role", ("role",)),
        Column("Status", ("is_active",)),
        Column("Last sign-in", ("last_login",)),
        Column(""),
    )

    def get_context(self):
        return {"roles": [(role.label, ROLE_HELP[role]) for role in Role]}

    def get_queryset(self):
        return User.members.all()

    def row(self, user):
        if not user.is_active:
            status = badge("Switched off", "bad")
        elif user.is_invited:
            status = badge("Invited", "warn")
        else:
            status = badge("Active", "ok")
        return [
            format_html(
                '<strong>{}</strong><span class="sub">{}</span>',
                user.full_name or user.email,
                user.email,
            ),
            user.get_role_display(),
            status,
            when(user.last_login),
            format_html(
                '<a class="btn btn-small" href="{}">Edit</a>',
                reverse("accounts:member_edit", args=[user.pk]),
            ),
        ]


def invite_email(request, user):
    if settings.SYSTEM_EMAIL_NEEDED and request.user.is_root and not is_ready("invitations"):
        messages.warning(
            request,
            f"{user} is on the team. Invitation emails are off, so copy the link and send it "
            "yourself, or switch them on under Password emails.",
        )
        return
    try:
        send_invitation(request, user)
    except TooManyInvitations:
        messages.error(request, f"Too many invitations today. Invite {user.email} again tomorrow.")
    except OSError:
        logger.exception("Invitation email failed for user %s", user.pk)
        messages.error(
            request,
            f"{user} is on the team, but the invitation email could not be sent. "
            "Open their page to send it again.",
        )
    else:
        messages.success(request, f"Invitation sent to {user.email}.")


def member_add(request):
    form = InviteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.company = request.company
        user.set_unusable_password()
        try:
            with transaction.atomic():
                require_room(request.company, "users")
                user.save()
        except LimitReached as error:
            form.add_error(None, str(error))
        else:
            invite_email(request, user)
            return redirect("accounts:team")
    return render(request, "accounts/member_form.html", {"form": form, "roles": _role_help()})


@transaction.atomic
def member_edit(request, pk):
    # One change to a company's team at a time, so two owners cannot demote each other and
    # leave nobody in charge.
    Company.objects.select_for_update().get(pk=request.company.pk)
    if not User.members.filter(pk=request.user.pk, role=Role.OWNER, is_active=True).exists():
        raise PermissionDenied
    member = get_object_or_404(User.members, pk=pk)
    if member == request.user:
        messages.info(request, "You cannot change your own role. Edit your profile here.")
        return redirect("accounts:profile")
    was_active = member.is_active
    form = MemberForm(request.POST or None, instance=member)
    if request.method == "POST" and form.is_valid():
        try:
            if member.is_active and not was_active:
                require_room(request.company, "users")
            form.save()
        except LimitReached as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"{member} saved.")
            return redirect("accounts:team")
    return render(
        request,
        "accounts/member_form.html",
        {"form": form, "member": member, "roles": _role_help()},
    )


@require_POST
def member_invite_again(request, pk):
    member = get_object_or_404(User.members, pk=pk, is_active=True)
    if member.is_invited:
        invite_email(request, member)
    return redirect("accounts:team")


@require_POST
def member_withdraw(request, pk):
    """Take back an invitation nobody used."""
    member = get_object_or_404(User.members, pk=pk)
    if member.is_invited and member != request.user:
        member.delete()
        messages.success(request, f"The invitation of {member.email} is withdrawn.")
    return redirect("accounts:team")


def _role_help():
    return [(role.label, ROLE_HELP[role]) for role in Role]


class ActivityView(TableView):
    template_name = "accounts/activity.html"
    columns = (
        Column("When", ("pk",)),
        Column("Email", ("email",), ("email",)),
        Column("Result", ("success",)),
        Column("Address", ("ip",), ("ip",)),
        Column("Browser", (), ("user_agent",)),
    )

    def get_queryset(self):
        return LoginActivity.in_company.all()

    def row(self, entry):
        return [
            when(entry.created_at),
            entry.email,
            badge("Signed in", "ok") if entry.success else badge("Failed", "bad"),
            entry.ip or "",
            browser(entry.user_agent),
        ]


def browser(user_agent):
    """A readable name. Order matters: most browsers also claim to be Chrome or Safari."""
    names = (("Edg", "Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("Chrome", "Chrome"))
    systems = (
        ("Android", "Android"),
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Windows", "Windows"),
        ("Mac OS", "Mac"),
        ("Linux", "Linux"),
    )
    name = next((label for key, label in (*names, ("Safari", "Safari")) if key in user_agent), "")
    system = next((label for key, label in systems if key in user_agent), "")
    return " on ".join(part for part in (name, system) if part) or "Unknown"
