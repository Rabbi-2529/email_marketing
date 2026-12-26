from django.shortcuts import render

from apps.accounts.models import LoginActivity, User
from apps.accounts.permissions import ROLE_HELP


def home(request):
    context = {"role_help": ROLE_HELP[request.user.role]}
    if request.user.can("team.manage"):
        team = User.members.filter(is_active=True)
        context["team_count"] = team.count()
        context["recent"] = LoginActivity.in_company.all()[:5]
    return render(request, "dashboard/home.html", context)
