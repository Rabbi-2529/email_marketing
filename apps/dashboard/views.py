from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from apps.accounts.models import LoginActivity, User
from apps.accounts.permissions import ROLE_HELP
from apps.billing.usage import usage_table
from apps.branding.services import get_branding
from apps.campaigns.models import Campaign, Recipient
from apps.contacts.models import Contact
from apps.reports.build import report_on
from apps.reports.figures import Period
from apps.sending.models import Domain


def home(request):
    report = report_on(Recipient.objects.all(), Period.of({}))
    state = Campaign.Status
    sent = Count("recipients", filter=Q(recipients__status=Recipient.Status.SENT))
    campaigns = Campaign.objects.filter(is_auto=False)
    context = {
        "today": timezone.localdate(),
        "role_help": ROLE_HELP[request.user.role],
        "report": report,
        "sent": f"{report.now['sent']:,}",
        "sent_before": f"{report.before['sent']:,}",
        "shares": report.now.shares if report.now["sent"] else {"opened": "–", "clicked": "–"},
        "contacts": Contact.objects.count(),
        "can_email": Contact.objects.sendable().count(),
        "coming": campaigns.filter(status=state.SCHEDULED).order_by("send_at")[:5],
        "latest": campaigns.exclude(started_at=None)
        .annotate(sent=sent)
        .order_by("-started_at")[:6],
    }
    if request.user.can("team.manage"):
        steps = _steps(request.company, bool(context["latest"]))
        done = sum(step["done"] for step in steps)
        context |= {
            "steps": steps,
            "steps_done": done,
            "steps_percent": round(100 * done / len(steps)),
            "team_count": User.members.filter(is_active=True).count(),
            "recent": LoginActivity.in_company.all()[:5],
        }
    if request.user.can("billing.manage"):
        context["usage"] = [row for row in usage_table(request.company) if row["used"] is not None]
    return render(request, "dashboard/home.html", context)


def _steps(company, has_sent):
    look = get_branding(company)
    ready = any(domain.is_ready for domain in Domain.objects.select_related("server"))
    rows = [
        (
            "Choose your colours",
            "Your emails and this panel use them.",
            "branding:edit",
            look.pk is not None,
        ),
        ("Add your logo", "It goes at the top of your emails.", "branding:edit", bool(look.logo)),
        (
            "Set up your sender email",
            "The address people see. It needs a domain you own.",
            "sending:home",
            ready,
        ),
        (
            "Add your contacts",
            "Upload an Excel or CSV file, or add people one by one.",
            "contacts:import_upload",
            Contact.objects.exists(),
        ),
        (
            "Send your first email",
            "Write it, choose who gets it, and send.",
            "campaigns:compose",
            has_sent,
        ),
        (
            "Invite your team",
            "Each person signs in on their own, with their own role.",
            "accounts:member_add",
            User.members.count() > 1,
        ),
    ]
    steps = [
        {"label": label, "help": text, "url_name": url_name, "done": done}
        for label, text, url_name, done in rows
    ]
    # The first one left is the one to do now.
    for step in steps:
        if not step["done"]:
            step["next"] = True
            break
    return steps
