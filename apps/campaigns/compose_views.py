from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from apps.billing.access import LimitReached
from apps.billing.usage import room
from apps.contacts.reader import FileProblem
from apps.core.cells import when_text
from apps.sending.mail import CannotSend, Email, send_message
from apps.sending.models import Message
from apps.templates_lib.details import available, sample_values
from apps.templates_lib.models import EmailKind, EmailTemplate
from apps.templates_lib.services import Draft, last_address

from . import compose, services
from .compose_form import WAYS, ComposeForm
from .models import Campaign

State = Campaign.Status


def page(request):
    earlier = None
    if request.GET.get("again", "").isdecimal():
        earlier = get_object_or_404(Campaign, pk=request.GET["again"][:18], is_direct=True)
    form = ComposeForm(
        request.POST or None,
        request.FILES or None,
        earlier=earlier,
        company=request.company,
        initial=_start(request, earlier),
    )
    if request.method == "POST":
        if form.testing:
            return _try(request, form)
        if form.is_valid():
            try:
                campaign, note = _send(request, form)
            except services.CampaignError as error:
                form.add_error(None, str(error))
            else:
                at = form.cleaned_data["send_at"]
                done = (
                    gettext("It goes out on %(when)s.") % {"when": when_text(at).rstrip(".")}
                    if at
                    else gettext("Your email is on its way.")
                )
                messages.success(request, f"{done} {note}".strip())
                if _by_script(request):
                    return JsonResponse({"go": reverse("campaigns:campaign", args=[campaign.pk])})
                return redirect("campaigns:campaign", campaign.pk)
        if _by_script(request):
            return JsonResponse({"errors": _errors(form)}, status=400)
    template = form["template"].value()
    context = {
        "form": form,
        "way": form["way"].value() or "typed",
        "ways": WAYS,
        "earlier": earlier,
        "earlier_people": earlier.recipients.count() if earlier else 0,
        "templates": EmailTemplate.objects.filter(is_quick=False)[:60],
        "template": EmailTemplate.objects.filter(pk=template).first()
        if str(template or "").isdecimal()
        else None,
        "senders": [s for s in form.fields["sender"].queryset if s.domain.is_ready],
        "details": available(),
        "left": room(request.company, "emails"),
    }
    return render(request, "campaigns/compose.html", context)


def _by_script(request):
    """The page sends the form itself, so a chosen file is still there after a mistake."""
    return request.headers.get("X-Requested-With") == "fetch"


def _errors(form):
    return {name: gettext(str(found[0])) for name, found in form.errors.items()}


def _start(request, earlier):
    """What the page shows first: the last sender and address, or an earlier email."""
    first = {"way": "typed", "look": "designed", "when": "now", "address": last_address()}
    last = earlier or Campaign.objects.filter(is_auto=False).exclude(sender=None).first()
    if last:
        first["sender"] = last.sender_id
    if earlier:
        email = earlier.email
        found = compose.read_back(email.design) if email else None
        first |= found or {"template": earlier.email_id}
        first |= {
            "name": earlier.name,
            "subject_b": earlier.subject_b,
            "test_percent": earlier.test_percent or 20,
            "test_by": earlier.test_by,
            "test_hours": earlier.test_hours,
            "subject": email.subject if email else earlier.subject,
        }
    chosen = request.GET.get("template", "")
    if chosen.isdecimal():
        email = EmailTemplate.objects.filter(pk=chosen[:18], is_quick=False).first()
        if email:
            first |= {"template": email.pk, "subject": email.subject}
    if request.GET.get("group", "").isdecimal():
        first |= {"way": "group", "groups": [f"list:{request.GET['group'][:18]}"]}
    return first


def _design(form):
    data = form.cleaned_data
    if data.get("template"):
        return data["template"].design
    return compose.write(
        data["content"],
        plain=data["look"] == "plain",
        address=data["address"],
        button=data["button"],
        link=data["link"],
    )


def _send(request, form):
    """Make the campaign and start it. Either all of it happens, or nothing."""
    data, people = form.cleaned_data, form.cleaned_data["people"]
    company, now = request.company, timezone.localtime()
    name = data["name"].strip() or f"{data['subject'][:70]} ({now:%d %b, %H:%M})"
    note = ""
    with transaction.atomic():
        email = EmailTemplate.objects.create(
            name=name[:100],
            kind=data["template"].kind if data["template"] else EmailKind.NEWS,
            subject=data["subject"],
            preheader=data["template"].preheader if data["template"] else "",
            design=_design(form),
            is_quick=True,
            by=request.user,
        )
        campaign = Campaign(name=name[:100], email=email, sender=data["sender"], by=request.user)
        if people is None:
            campaign.everyone, campaign.audience = form.audience()
        else:
            campaign.is_direct, campaign.columns = True, people.columns
        if data.get("subject_b"):
            campaign.subject_b = data["subject_b"]
            campaign.test_percent = data["test_percent"]
            campaign.test_by, campaign.test_hours = data["test_by"], data["test_hours"]
        campaign.save()
        if people is not None:
            blocked = compose.put_on_list(campaign, people)
            note = people.left_out(blocked)
        services.approve(company, campaign, request.user, data["send_at"])
        if form.earlier and form.earlier.status == State.DRAFT:
            form.earlier.delete()  # this one takes its place
    return campaign, note


def _try(request, form):
    """Show the email, or send it to the person writing it."""
    if not form.is_valid():
        return JsonResponse({"errors": _errors(form)}, status=400)
    data = form.cleaned_data
    columns, own = [], {}
    if data["way"] == "dynamic" and data.get("file"):
        try:
            found = compose.look_at(data["file"])["columns"]
        except FileProblem as problem:
            return JsonResponse({"errors": {"file": gettext(str(problem))}}, status=400)
        own = {c["key"]: c["sample"] for c in found if c["key"] and c["sample"]}
        columns = [c["key"] for c in found if c["key"]]
    elif form.earlier:
        columns, own = form.earlier.columns, {}
    draft = Draft(request.company, _design(form), data["subject"], "", columns)
    if draft.problems:
        return JsonResponse({"errors": {"content": draft.problems[0]["text"]}}, status=400)
    values = sample_values(request.company) | own
    if data["way"] != "dynamic" and form.earlier:
        values = services.sample(request.company, form.earlier)
    if form.data["only"] == "preview":
        subject, html, _ = draft.compile(preview=True, dark=False).fill(values)
        return JsonResponse({"subject": subject, "html": html})
    subject, html, text = draft.compile().fill(values)
    try:
        message = send_message(
            request.company,
            data["sender"],
            Email(request.user.email, f"[Test] {subject}", text, html),
            kind=Message.Kind.TEST,
            by=request.user,
        )
    except (CannotSend, LimitReached) as error:
        return JsonResponse({"errors": {"sender": str(error)}}, status=400)
    if message.status == Message.Status.FAILED:
        return JsonResponse({"errors": {"sender": message.error}}, status=400)
    return JsonResponse(
        {"text": gettext("Test sent to %(email)s.") % {"email": request.user.email}}
    )


@require_POST
def columns(request):
    """The page asks this as soon as a file is chosen."""
    upload = request.FILES.get("file")
    if upload is None:
        return JsonResponse({"error": gettext("Choose a file.")}, status=400)
    try:
        return JsonResponse(compose.look_at(upload))
    except FileProblem as problem:
        return JsonResponse({"error": str(problem)}, status=400)
