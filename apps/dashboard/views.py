from django.shortcuts import render

from apps.accounts.models import LoginActivity, User
from apps.accounts.permissions import ROLE_HELP
from apps.branding.services import get_branding
from apps.campaigns.models import Campaign
from apps.contacts.models import Contact
from apps.sending.models import Domain


def home(request):
    context = {"role_help": ROLE_HELP[request.user.role]}
    if request.user.can("team.manage"):
        team = User.members.filter(is_active=True)
        look = get_branding(request.company)
        domains = Domain.objects.select_related("server")
        sent = Campaign.objects.exclude(started_at=None).exists()
        context["steps"] = [
            ("Choose your colours", "branding:edit", look.pk is not None),
            ("Add your logo", "branding:edit", bool(look.logo)),
            ("Set up your sending domain", "sending:home", any(d.is_ready for d in domains)),
            ("Add your contacts", "contacts:import_upload", Contact.objects.exists()),
            ("Send your first campaign", "campaigns:add", sent),
            ("Invite your team", "accounts:member_add", User.members.count() > 1),
        ]
        context["team_count"] = team.count()
        context["recent"] = LoginActivity.in_company.all()[:5]
    return render(request, "dashboard/home.html", context)
