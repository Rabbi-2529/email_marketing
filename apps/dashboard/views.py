from django.shortcuts import render

from apps.accounts.models import LoginActivity, User
from apps.accounts.permissions import ROLE_HELP
from apps.branding.services import get_branding
from apps.campaigns.models import Campaign, Recipient
from apps.contacts.models import Contact
from apps.reports.build import report_on
from apps.reports.figures import Period
from apps.sending.models import Domain


def home(request):
    report = report_on(Recipient.objects.all(), Period.of({}))
    state = Campaign.Status
    context = {
        "role_help": ROLE_HELP[request.user.role],
        "report": report,
        "coming": Campaign.objects.filter(status=state.SCHEDULED).order_by("send_at")[:4],
        "latest": Campaign.objects.filter(is_auto=False)
        .exclude(started_at=None)
        .order_by("-started_at")[:4],
    }
    if request.user.can("team.manage"):
        team = User.members.filter(is_active=True)
        look = get_branding(request.company)
        domains = Domain.objects.select_related("server")
        sent = Campaign.objects.filter(is_auto=False).exclude(started_at=None).exists()
        context["steps"] = [
            ("Choose your colours", "branding:edit", look.pk is not None),
            ("Add your logo", "branding:edit", bool(look.logo)),
            ("Set up your sender email", "sending:home", any(d.is_ready for d in domains)),
            ("Add your contacts", "contacts:import_upload", Contact.objects.exists()),
            ("Send your first email", "campaigns:compose", sent),
            ("Invite your team", "accounts:member_add", User.members.count() > 1),
        ]
        context["team_count"] = team.count()
        context["recent"] = LoginActivity.in_company.all()[:5]
    return render(request, "dashboard/home.html", context)
