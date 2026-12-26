"""The panel pages about the API, and its documentation."""

from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.billing.access import access_for
from apps.branding.services import product_name
from apps.core.cells import badge, when
from apps.core.tables import Column, TableView
from apps.sending.models import Message
from apps.webhooks.forms import MOST, WebhookForm
from apps.webhooks.models import Webhook, new_secret
from apps.webhooks.outbox import send_test

from . import docs, keys
from .forms import KeyForm, RootKeyForm
from .models import ApiKey, RootKey


@require_GET
def home(request):
    context = {
        "has_api": access_for(request.company).has("api"),
        "keys": ApiKey.objects.filter(revoked_at=None),
        "hooks": Webhook.objects.all(),
        "base": f"{settings.SITE_URL}/api/v1",
    }
    return render(request, "api/home.html", context)


def _included(request):
    if access_for(request.company).has("api"):
        return True
    messages.error(request, "Your package does not include the API.")
    return False


# --- Keys -------------------------------------------------------------------


def key_add(request):
    if not _included(request):
        return redirect("api_pages:home")
    form = KeyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Shown on this answer only. It is not kept anywhere, not even in the session.
        text = keys.make(form.save(commit=False), request.user)
        return _shown_once(request, form.instance, text, "api_pages:home")
    return render(request, "api/form.html", {"form": form, "title": "New API key"})


def _shown_once(request, key, text, back):
    answer = render(request, "api/key.html", {"key": key, "text": text, "back": back})
    answer["Cache-Control"] = "no-store"
    return answer


@require_POST
def key_revoke(request, pk):
    key = get_object_or_404(ApiKey, pk=pk)
    ApiKey.objects.filter(pk=pk, revoked_at=None).update(revoked_at=timezone.now())
    messages.success(request, f"{key} no longer works.")
    return redirect("api_pages:home")


# --- Webhooks ---------------------------------------------------------------


def hook_add(request):
    if not _included(request):
        return redirect("api_pages:home")
    if Webhook.objects.count() >= MOST:
        messages.error(request, f"You can have {MOST} webhooks.")
        return redirect("api_pages:home")
    form = WebhookForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        hook = form.save()
        messages.success(request, "Webhook added. Send it a test to see if it works.")
        return redirect("api_pages:hook", hook.pk)
    return render(request, "api/form.html", {"form": form, "title": "New webhook"})


def hook(request, pk):
    hook = get_object_or_404(Webhook, pk=pk)
    form = WebhookForm(request.POST or None, instance=hook)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Webhook saved.")
        return redirect("api_pages:hook", pk)
    context = {
        "hook": Webhook.objects.get(pk=pk),
        "form": form,
        "calls": hook.calls.all()[:20],
        "waiting": hook.notices.filter(sent_at=None).count(),
    }
    return render(request, "api/hook.html", context)


@require_POST
def hook_test(request, pk):
    call = send_test(get_object_or_404(Webhook, pk=pk))
    if call.is_ok:
        messages.success(request, f"It works: your server answered {call.status}.")
    else:
        messages.error(request, f"The test failed. {call.error}")
    return redirect("api_pages:hook", pk)


@require_POST
def hook_secret(request, pk):
    hook = get_object_or_404(Webhook, pk=pk)
    hook.secret = new_secret()
    hook.save(update_fields=["secret", "updated_at"])
    messages.success(request, "New secret made. Put it in your program now: the old one is gone.")
    return redirect("api_pages:hook", pk)


@require_POST
def hook_delete(request, pk):
    get_object_or_404(Webhook, pk=pk).delete()
    messages.success(request, "Webhook deleted.")
    return redirect("api_pages:home")


# --- Emails through the API -------------------------------------------------


class MessagesView(TableView):
    template_name = "api/messages.html"
    columns = (
        Column("To", ("to",), ("to",)),
        Column("Subject", (), ("subject",)),
        Column("Reference", ("reference",), ("reference",)),
        Column("Result", ("status",)),
        Column("Taken in", ("pk",)),
    )

    def get_context(self):
        return {"states": Message.Status.choices}

    def get_queryset(self):
        rows = Message.objects.filter(kind=Message.Kind.API)
        if self.filter("status") in Message.Status:
            rows = rows.filter(status=self.filter("status"))
        return rows

    def row(self, message):
        state = badge(message.get_status_display(), message.tone)
        for moment, text in (
            (message.complained_at, "Marked as spam"),
            (message.bounced_at, "Bounced"),
            (message.unsubscribed_at, "Unsubscribed"),
        ):
            if moment:
                state = badge(text, "warn")
                break
        return [message.to, message.subject, message.reference, state, when(message.created_at)]


# --- Documentation ----------------------------------------------------------


@require_GET
def documentation(request):
    context = {
        "sections": docs.sections(),
        "base": f"{settings.SITE_URL}/api/v1",
        "first": docs.first_email(),
        "check": docs.CHECK,
        "events": docs.EVENTS,
        "kinds": Webhook.Kind.choices,
        "per_minute": settings.API_PER_MINUTE,
    }
    return render(request, "api/docs.html", context)


@require_GET
def openapi(request):
    schema = docs.schema()
    schema = {**schema, "info": {**schema["info"], "title": f"{product_name()} API"}}
    return JsonResponse(schema, json_dumps_params={"indent": 1})


# --- Root -------------------------------------------------------------------


@require_GET
def root_home(request):
    context = {
        "keys": RootKey.objects.filter(revoked_at=None),
        "sections": docs.sections(for_root=True),
        "base": f"{settings.SITE_URL}/api/v1/root",
    }
    return render(request, "console/api.html", context)


def root_key_add(request):
    form = RootKeyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        text = keys.make(form.save(commit=False), request.user)
        return _shown_once(request, form.instance, text, "api_pages:root")
    return render(request, "api/form.html", {"form": form, "title": "New root API key"})


@require_POST
def root_key_revoke(request, pk):
    key = get_object_or_404(RootKey, pk=pk)
    RootKey.objects.filter(pk=pk, revoked_at=None).update(revoked_at=timezone.now())
    messages.success(request, f"{key} no longer works.")
    return redirect("api_pages:root")
