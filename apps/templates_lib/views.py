import json

from django.contrib import messages
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from apps.billing.access import LimitReached
from apps.contacts.models import Segment, clean_email
from apps.sending.mail import CannotSend, Email, send_message
from apps.sending.models import Message, Sender

from .blocks import BLOCKS, Cleaner, DesignError, moment, new_block, schema
from .details import available, sample_values
from .models import EmailKind, EmailTemplate, Picture, SavedBlock
from .pictures import add_picture, countdown_png
from .render import COUNTDOWN_SALT
from .services import Draft
from .starters import STARTERS, starter


def emails(request):
    rows = EmailTemplate.objects.filter(is_quick=False).select_related("by")
    kind, search = request.GET.get("kind", ""), request.GET.get("q", "").strip()
    if kind in EmailKind:
        rows = rows.filter(kind=kind)
    if search:
        rows = rows.filter(name__icontains=search)
    page = Paginator(rows, 12).get_page(request.GET.get("page"))
    return render(
        request,
        "emails/list.html",
        {"page": page, "kinds": EmailKind.choices, "kind": kind, "search": search},
    )


def choose(request):
    """The 12 starting designs, in the company's own colours."""
    kinds = [(kind, kind.label, STARTERS[kind][0]) for kind in EmailKind]
    if request.method == "POST":
        kind = request.POST.get("kind")
        if kind not in EmailKind:
            raise Http404
        subject, preheader, design = starter(kind)
        email = EmailTemplate.objects.create(
            name=EmailKind(kind).label,
            kind=kind,
            subject=subject,
            preheader=preheader,
            design=design,
            by=request.user,
        )
        return redirect("emails:edit", email.pk)
    return render(request, "emails/choose.html", {"kinds": kinds})


def email_page(html):
    """An email shown on its own. It has no scripts, and this makes sure none can run."""
    response = HttpResponse(html)
    response["Content-Security-Policy"] = (
        "default-src 'none'; img-src * data:; style-src 'unsafe-inline'; sandbox allow-same-origin"
    )
    return response


@require_GET
@xframe_options_sameorigin
def starter_preview(request, kind):
    if kind not in EmailKind:
        raise Http404
    subject, preheader, design = starter(kind)
    draft = Draft(request.company, design, subject, preheader)
    return email_page(
        draft.compile(preview=True, dark=False).fill(sample_values(request.company))[1]
    )


@require_GET
@xframe_options_sameorigin
def email_preview(request, pk):
    email = get_object_or_404(EmailTemplate, pk=pk)
    draft = Draft(request.company, email.design, email.subject, email.preheader, email.columns)
    values = sample_values(request.company, email.columns)
    return email_page(draft.compile(preview=True, dark=False).fill(values)[1])


def edit(request, pk):
    email = get_object_or_404(EmailTemplate, pk=pk)
    pictures = Picture.objects.filter(pk__in=_pictures_in(email.design))
    setup = {
        **schema(),
        "design": email.design,
        "revision": email.revision,
        "email": email.pk,
        "details": {**available(), **{c: c.replace("_", " ").capitalize() for c in email.columns}},
        "segments": list(Segment.objects.values_list("pk", "name")),
        "saved": [[s.pk, s.name, s.block] for s in SavedBlock.objects.all()],
        "pictures": {p.pk: p.url for p in pictures},
        "fresh": {kind: new_block(kind) for kind in BLOCKS},
        "urls": {
            "save": reverse("emails:save", args=[pk]),
            "preview": reverse("emails:preview"),
            "test": reverse("emails:test"),
            "pictures": reverse("emails:pictures"),
            "blocks": reverse("emails:blocks"),
        },
    }
    context = {
        "email": email,
        "setup": setup,
        "kinds": EmailKind.choices,
        "senders": Sender.objects.select_related("domain__server"),
        "step": getattr(email, "step", None),
        "own_address_only": not request.user.can("campaigns.send"),
    }
    return render(request, "emails/edit.html", context)


def _pictures_in(design):
    for block in design.get("blocks", []):
        for holder in (block, *block.get("items", [])):
            if holder.get("picture"):
                yield holder["picture"]


MAX_BODY = 1_000_000


def _draft(request):
    """The design in the request body, checked. Raises DesignError if it makes no sense."""
    if len(request.body) > MAX_BODY:
        raise DesignError("The email is too large.")
    try:
        data = json.loads(request.body)
    except ValueError:
        raise DesignError("The email could not be read.") from None
    if not isinstance(data, dict):
        raise DesignError("The email could not be read.")
    design, subject, preheader = data.get("design"), data.get("subject"), data.get("preheader")
    known = data.get("email")
    email = EmailTemplate.objects.filter(pk=known).first() if type(known) is int else None
    data["columns"] = email.columns if email else []
    return data, Draft(request.company, design, subject, preheader, data["columns"])


def _refuse(error, status=400):
    return JsonResponse({"error": str(error)}, status=status)


@require_POST
def preview(request):
    try:
        data, draft = _draft(request)
    except DesignError as error:
        return _refuse(error)
    values = sample_values(request.company, data["columns"])
    compiled = draft.compile(preview=True, dark=data.get("dark") is True)
    subject, html, _ = compiled.fill(values)
    problems = draft.problems
    real = draft.compile().fill(values)[1]
    if draft.too_long(real):
        text = "This email is so long that Gmail will cut off the end. Remove some blocks."
        problems = [*problems, {"block": "", "text": text}]
    return JsonResponse({"html": html, "subject": subject, "problems": problems})


@require_POST
def save(request, pk):
    try:
        data, draft = _draft(request)
    except DesignError as error:
        return _refuse(error)
    name = " ".join(str(data.get("name") or "").split())[:100]
    if not name:
        return _refuse("Give the email a name.")
    with transaction.atomic():
        email = get_object_or_404(EmailTemplate.objects.select_for_update(), pk=pk)
        if data.get("revision") != email.revision:
            who = f" by {email.by}" if email.by else ""
            return _refuse(
                f"This email was changed{who} after you opened it. Reload to see that version.", 409
            )
        email.name, email.subject, email.preheader = name, draft.subject, draft.preheader
        if data.get("kind") in EmailKind:
            email.kind = data["kind"]
        email.design, email.by = draft.design, request.user
        email.revision += 1
        email.save()
    return JsonResponse({"revision": email.revision, "problems": draft.problems})


@require_POST
def send_test(request):
    """Send the design on the screen, saved or not, filled with an invented person."""
    try:
        data, draft = _draft(request)
    except DesignError as error:
        return _refuse(error)
    sender = data.get("sender")
    sender = (
        Sender.objects.select_related("domain__server").filter(pk=sender).first()
        if type(sender) is int
        else None
    )
    if sender is None:
        return _refuse("Choose a From address.")
    to = clean_email(str(data.get("to") or ""))
    try:
        validate_email(to)
    except ValidationError:
        return _refuse("Enter an email address.")
    if to != clean_email(request.user.email) and not request.user.can("campaigns.send"):
        return _refuse("You can send tests to your own address only.")
    if not draft.subject:
        return _refuse("Write a subject first.")
    subject, html, text = draft.compile().fill(sample_values(request.company, data["columns"]))
    try:
        message = send_message(
            request.company,
            sender,
            Email(to, f"[Test] {subject}", text, html),
            kind=Message.Kind.TEST,
            by=request.user,
        )
    except (CannotSend, LimitReached) as error:
        return _refuse(error)
    if message.status == Message.Status.FAILED:
        return _refuse(message.error)
    return JsonResponse({"text": f"Sent to {to}."})


@require_POST
def copy(request, pk):
    email = get_object_or_404(EmailTemplate, pk=pk)
    email.pk, email.name, email.revision = None, f"{email.name[:92]} (copy)", 1
    email.by, email._state.adding = request.user, True
    email.save()
    messages.success(request, f"{email.name} made.")
    return redirect("emails:edit", email.pk)


@require_POST
def delete(request, pk):
    email = get_object_or_404(EmailTemplate, pk=pk)
    email.delete()
    messages.success(request, f"{email.name} deleted.")
    return redirect("emails:emails")


def pictures(request):
    """The company's picture library, and adding to it."""
    if request.method == "POST":
        if "file" not in request.FILES:
            return _refuse("Choose a picture.")
        try:
            picture = add_picture(request.FILES["file"])
        except ValidationError as error:
            return _refuse(" ".join(error.messages))
        return JsonResponse({"id": picture.pk, "url": picture.url})
    page = Paginator(Picture.objects.all(), 24).get_page(request.GET.get("page"))
    rows = [{"id": p.pk, "url": p.url, "name": p.name} for p in page]
    return JsonResponse({"pictures": rows, "more": page.has_next()})


@require_POST
def saved_blocks(request):
    """Keep one block for other emails, or remove a kept one."""
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return _refuse("The block could not be read.")
    if type(data.get("remove")) is int:
        SavedBlock.objects.filter(pk=data["remove"]).delete()
        return JsonResponse({})
    name = " ".join(str(data.get("name") or "").split())[:80]
    if not name:
        return _refuse("Give the block a name.")
    if SavedBlock.objects.count() >= 100:
        return _refuse("You have 100 saved blocks already. Remove one first.")
    try:
        clean = Cleaner().design({"blocks": [data.get("block")]})["blocks"][0]
    except DesignError as error:
        return _refuse(error)
    if clean["type"] == "footer":
        return _refuse("Every email has its own footer already.")
    saved = SavedBlock.objects.create(name=name, block=clean)
    return JsonResponse({"id": saved.pk, "name": saved.name, "block": saved.block})


@require_GET
def countdown(request, code):
    """The picture inside an email. The code is signed, so nobody can make their own."""
    try:
        ends, back, ink = signing.loads(code, salt=COUNTDOWN_SALT)
    except signing.BadSignature:
        raise Http404 from None
    response = HttpResponse(
        countdown_png(moment(ends) - timezone.now(), back, ink), content_type="image/png"
    )
    response["Cache-Control"] = "no-cache, no-store, max-age=0"
    return response


@require_GET
def unsubscribe_example(request):
    """Where the unsubscribe link in a test email goes."""
    return render(request, "emails/unsubscribe_example.html")
