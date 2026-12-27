from datetime import timedelta

from django.contrib import messages
from django.core import signing
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.branding.services import get_branding
from apps.contacts.models import Suppression
from apps.contacts.services import active_fields
from apps.core.cells import badge, link, when, when_text
from apps.core.dates import parse_day
from apps.core.sheets import csv_response, download, safe_cell
from apps.core.tables import Column, TableView
from apps.core.tenancy import company_context
from apps.reports.build import REACTIONS, people
from apps.reports.figures import LABELS
from apps.reports.pdf import Paper
from apps.sending.models import Message, Sender, SendingServer
from apps.templates_lib.details import fill_text, sample_values
from apps.templates_lib.models import EmailTemplate
from apps.templates_lib.services import Draft
from apps.templates_lib.views import email_page

from . import amazon, engine, events, returns, services
from .audience import names
from .forms import CampaignForm, ScheduleForm
from .links import find
from .models import Campaign, Event, Recipient

State = Campaign.Status


class CampaignsView(TableView):
    template_name = "campaigns/list.html"
    columns = (
        Column("Campaign", ("name",), ("name", "subject")),
        Column("Status", ("status",)),
        Column("Sent"),
        Column("When"),
    )

    def get_context(self):
        counts = dict(
            Campaign.objects.filter(is_auto=False)
            .order_by()
            .values_list("status")
            .annotate(Count("pk"))
        )
        tiles = [("", "All campaigns", "", sum(counts.values()))]
        tiles += [
            (state, state.label, Campaign.TONES[state], counts[state])
            for state in State
            if state in counts
        ]
        return {"states": State.choices, "tiles": tiles}

    def get_queryset(self):
        rows = Campaign.objects.filter(is_auto=False)
        status = self.filter("status")
        return rows.filter(status=status) if status in State else rows

    def get_page(self, queryset):
        sent = Count("recipients", filter=Q(recipients__status=Recipient.Status.SENT))
        self.sample = sample_values(self.request.company)
        return queryset.annotate(sent=sent)

    def row(self, campaign):
        moment = campaign.finished_at or campaign.started_at or campaign.send_at
        return [
            format_html(
                '{}<span class="sub">{}</span>',
                link(campaign.name, reverse("campaigns:campaign", args=[campaign.pk])),
                fill_text(campaign.subject, self.sample) or "Not approved yet",
            ),
            badge(campaign.get_status_display(), campaign.tone),
            f"{campaign.sent:,} of {campaign.total:,}" if campaign.total else "",
            when(moment) if moment else format_html(
                '<span class="muted">Made {}</span>', when(campaign.created_at)
            ),
        ]  # fmt: skip


def campaign_form(request, pk=None):
    campaign = get_object_or_404(Campaign, pk=pk) if pk else Campaign()
    if pk and campaign.status != State.DRAFT:
        messages.info(request, "Only a draft can be changed.")
        return redirect("campaigns:campaign", pk)
    if campaign.is_direct:
        return redirect(f"{reverse('campaigns:compose')}?again={pk}")
    first = {}
    if not pk and request.GET.get("email", "").isdecimal():
        email = EmailTemplate.objects.filter(pk=request.GET["email"][:18]).first()
        first = {"email": email, "name": email.name} if email else {}
    form = CampaignForm(
        request.POST or None, instance=campaign, initial=first, company=request.company
    )
    if request.method == "POST" and form.is_valid():
        form.instance.by = form.instance.by or request.user
        if pk and not Campaign.objects.filter(pk=pk, status=State.DRAFT).exists():
            messages.info(request, "Only a draft can be changed.")
        else:
            form.save()
        return redirect("campaigns:campaign", form.instance.pk)
    context = {
        "form": form,
        "campaign": campaign,
        "has_emails": EmailTemplate.objects.filter(is_quick=False).exists(),
        "has_senders": Sender.objects.exists(),
    }
    return render(request, "campaigns/form.html", context)


@require_GET
def campaign_detail(request, pk):
    campaign = get_object_or_404(
        Campaign.objects.select_related("sender__domain__server", "email", "by", "approved_by"),
        pk=pk,
    )
    counts = services.counts(campaign)
    if "progress" in request.GET:
        return JsonResponse(
            {
                "status": campaign.status,
                "note": campaign.note,
                "percent": counts["percent"],
                "done": counts["finished"],
            }
        )
    context = {
        "campaign": campaign,
        "counts": counts,
        "subject": fill_text(
            campaign.subject or (campaign.email.subject if campaign.email else ""),
            services.sample(request.company, campaign),
        ),
        "chosen": names(campaign),
        "ended": campaign.status in (State.SENT, State.STOPPED),
        "problems": campaign.recipients.filter(
            status__in=(Recipient.Status.FAILED, Recipient.Status.UNSURE)
        )[:8],
    }
    if campaign.test_percent and campaign.started_at:
        context["versions"] = services.test_result(campaign)
    if campaign.started_at:
        context["report"] = services.report(campaign)
    if campaign.status == State.DRAFT:
        context["review"] = services.review(request.company, campaign)
        context["schedule"] = ScheduleForm()
        if campaign.per_hour and context["review"]["people"] > campaign.per_hour:
            context["hours"] = -(-context["review"]["people"] // campaign.per_hour)
    return render(request, "campaigns/detail.html", context)


@require_GET
def campaign_pdf(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.started_at is None:
        messages.info(request, "There is nothing to report before it is sent.")
        return redirect("campaigns:campaign", pk)
    found, look = services.report(campaign), get_branding(request.company)
    paper = Paper(look, look.display_name or request.company.name, campaign.name,
                  f"sent {when_text(campaign.started_at)}")  # fmt: skip
    paper.tiles(
        [("Emails sent", f"{found['sent']:,}", f"{found['arrived']:,} did not come back")]
        + [(LABELS[n], found[f"{n}_share"], people(found[n])) for n in REACTIONS
           if campaign.track or n not in ("clicked", "opened")]
    )  # fmt: skip
    if found["links"]:
        paper.section("Links", 40)
        rows = [[one["url"], f"{one['people']:,}"] for one in found["links"]]
        paper.table(["Address", "People"], rows, [150, 30])
    return download(paper.done(), "application/pdf", f"campaign-{pk}.pdf")


@require_GET
def people_export(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    response, writer = csv_response(f"campaign-{pk}")
    writer.writerow(
        ["Email", "Result", "Sent", "Opened", "Clicked", "Bounced", "Marked as spam",
         "Unsubscribed", "Times opened", "Times clicked", "Details"]
    )  # fmt: skip
    moments = ("sent_at", *(f"{name}_at" for name in services.AFTERWARDS))
    labels = dict(Recipient.Status.choices)
    people = campaign.recipients.order_by("pk")
    for email, status, *times, opens, clicks, error in people.values_list(
        "email", "status", *moments, "opens", "clicks", "error"
    ).iterator(chunk_size=2000):
        times = [f"{timezone.localtime(t):%Y-%m-%d %H:%M}" if t else "" for t in times]
        writer.writerow([safe_cell(email), labels[status], *times, opens, clicks, safe_cell(error)])
    return response


@require_GET
@xframe_options_sameorigin
def campaign_preview(request, pk):
    campaign = get_object_or_404(Campaign.objects.select_related("email"), pk=pk)
    source = campaign.email if campaign.status == State.DRAFT else campaign
    if source is None:
        raise Http404
    if request.GET.get("version") == "b" and campaign.design_b:
        draft = engine.version(request.company, campaign, "b")
    else:
        draft = Draft(
            request.company, source.design, source.subject, source.preheader, campaign.columns
        )
    compiled = draft.compile(preview=True, dark=False)
    return email_page(compiled.fill(services.sample(request.company, campaign))[1])


DID = {
    "opened": ("Opened", "info"),
    "clicked": ("Clicked", "ok"),
    "not_opened": ("Not opened", "plain"),
    "unsubscribed": ("Unsubscribed", "warn"),
    "bounced": ("Bounced", "bad"),
    "complained": ("Marked as spam", "bad"),
}
REPEATED = {"opened": "opens", "clicked": "clicks"}


class PeopleView(TableView):
    template_name = "campaigns/people.html"
    columns = (
        Column("Email", ("email",), ("email",)),
        Column("Result", ("status",)),
        Column("Afterwards", ("clicks", "opens")),
        Column("Sent", ("sent_at",)),
        Column("Details"),
    )
    default_order = ("pk",)

    def get(self, request, pk):
        self.campaign = get_object_or_404(Campaign, pk=pk)
        return super().get(request)

    def get_context(self):
        return {"campaign": self.campaign, "states": Recipient.Status.choices, "did": DID}

    def get_queryset(self):
        bounce = Event.objects.filter(recipient=OuterRef("pk"), kind=Event.Kind.BOUNCE)
        rows = self.campaign.recipients.annotate(returned=Subquery(bounce.values("detail")[:1]))
        status = self.filter("status")
        rows = rows.filter(status=status) if status in Recipient.Status else rows
        did = self.filter("did")
        if did == "not_opened":
            return rows.filter(status=Recipient.Status.SENT, bounced_at=None, opened_at=None)
        return rows.filter(**{f"{did}_at__isnull": False}) if did in DID else rows

    def row(self, person):
        did = []
        for name, (label, tone) in DID.items():
            if name in services.AFTERWARDS and getattr(person, f"{name}_at"):
                times = getattr(person, REPEATED[name]) if name in REPEATED else 1
                did.append(badge(f"{label} {times}×" if times > 1 else label, tone))
        return [
            person.email,
            badge(person.get_status_display(), person.tone),
            format_html_join(" ", "{}", ((one,) for one in did)),
            when(person.sent_at) if person.sent_at else "",
            person.error or person.returned or "",
        ]


def calendar(request):
    """FullCalendar asks the same address for each month it shows."""
    if "start" not in request.GET:
        return render(request, "campaigns/calendar.html")
    start, end = (parse_day(request.GET.get(name)) for name in ("start", "end"))
    if not start or not end or not timedelta(0) <= end - start <= timedelta(days=62):
        return JsonResponse({"error": "Bad dates"}, status=400)
    span = (start, end)
    rows = Campaign.objects.filter(
        Q(started_at__date__range=span) | Q(started_at=None, send_at__date__range=span)
    ).exclude(Q(status=State.DRAFT) | Q(is_auto=True))
    events = [
        {
            "title": campaign.name,
            "start": timezone.localtime(campaign.started_at or campaign.send_at).isoformat(),
            "url": reverse("campaigns:campaign", args=[campaign.pk]),
            "classNames": [f"event-{campaign.tone}"],
            "extendedProps": {"kind": campaign.get_status_display()},
        }
        for campaign in rows[:500]
    ]
    return JsonResponse(events, safe=False)


# --- Changing its course ----------------------------------------------------


def _act(request, pk, action, done):
    rows = Campaign.objects.filter(is_auto=False).select_related("sender__domain__server")
    campaign = get_object_or_404(rows, pk=pk)
    try:
        action(campaign)
    except services.CampaignError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, done)
    return redirect("campaigns:campaign", pk)


@require_POST
def send_now(request, pk):
    return _act(
        request,
        pk,
        lambda campaign: services.approve(request.company, campaign, request.user),
        "On its way. You can leave this page; it carries on.",
    )


@require_POST
def schedule(request, pk):
    form = ScheduleForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a day and time.")
        return redirect("campaigns:campaign", pk)
    at = form.cleaned_data["send_at"]
    return _act(
        request,
        pk,
        lambda campaign: services.approve(request.company, campaign, request.user, at),
        f"Scheduled for {when_text(at)}.",
    )


@require_POST
def unschedule(request, pk):
    return _act(request, pk, services.unschedule, "Back to a draft. Nothing will be sent.")


@require_POST
def pause(request, pk):
    return _act(request, pk, services.pause, "Paused. A few emails may still be leaving.")


@require_POST
def resume(request, pk):
    return _act(request, pk, lambda c: services.resume(request.company, c), "Sending again.")


@require_POST
def stop(request, pk):
    return _act(request, pk, lambda c: services.stop(request.company, c), "Stopped for good.")


@require_POST
def copy(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk, is_auto=False)
    if campaign.is_direct:
        return redirect(f"{reverse('campaigns:compose')}?again={pk}")
    made = services.copy(campaign, request.user)
    messages.success(request, "Copied. Check it, then send.")
    return redirect("campaigns:edit", made.pk)


@require_POST
def delete(request, pk):
    """Only a draft. Everything sent stays, as a record of who got what."""
    deleted, _ = Campaign.objects.filter(pk=pk, status=State.DRAFT).delete()
    if not deleted:
        messages.error(request, "Only a draft can be deleted.")
        return redirect("campaigns:campaign", pk)
    messages.success(request, "Draft deleted.")
    return redirect("campaigns:campaigns")


# --- For the people who got the email ---------------------------------------


def _person(code, kinds=Recipient):
    """(company, their Recipient), or 404."""
    try:
        company, person = find(code)
    except signing.BadSignature:
        raise Http404 from None
    if not isinstance(person, kinds):
        raise Http404
    return company, person


PIXEL = bytes.fromhex(
    "47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b"
)


@never_cache
def opened(request, code):
    company, person = _person(code)
    with company_context(company):
        events.record_open(person, events.is_machine(request, person))
    return HttpResponse(PIXEL, content_type="image/gif")


@never_cache
def clicked(request, code, number):
    """Goes only to addresses the company put in this campaign, so it cannot be abused to
    send people elsewhere."""
    company, person = _person(code)
    links = person.campaign.links
    if not 1 <= number <= len(links):
        raise Http404
    with company_context(company):
        values = person.details(company, active_fields())
        events.record_click(person, number, events.is_machine(request, person))
    return redirect(fill_text(links[number - 1], values))


@csrf_exempt  # the signature inside is the proof
@require_POST
def amazon_notice(request, pk):
    server = get_object_or_404(SendingServer, pk=pk, kind=SendingServer.Kind.SES)
    try:
        notice = amazon.read(request.body, server.topic)
        if notice["Type"] == "SubscriptionConfirmation":
            amazon.confirm(notice)
        else:
            returns.apply(amazon.reports(notice))
    except amazon.Refused as error:
        return HttpResponse(str(error), status=403, content_type="text/plain")
    return HttpResponse("OK", content_type="text/plain")


@csrf_exempt  # inboxes press the button for the reader; the signed code is the proof
def unsubscribe(request, code):
    """GET asks first, because virus scanners open every link in an email."""
    company, person = _person(code, (Recipient, Message))
    with company_context(company):
        request.company = company  # the page wears the company's colours
        blocked = Suppression.objects.filter(email=person.email)
        again = request.method == "POST" and bool(request.POST.get("again"))
        # Only right away: later the click may be somebody else's, such as the company's own.
        just_now = timezone.now() - timedelta(minutes=10)
        if again:
            again = not blocked.exists() or blocked.filter(created_at__gte=just_now).exists()
            if again:
                events.subscribe_again(person)
        elif request.method == "POST":
            events.unsubscribe(person)
        context = {
            "person": person,
            "out": blocked.exists(),
            "just_now": blocked.filter(created_at__gte=just_now).exists(),
            "back": again,
        }
        return render(request, "campaigns/unsubscribe.html", context)
