"""Root's mail services."""

from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.branding.services import product_name
from apps.campaigns.returns import InboxError, check_inbox
from apps.core.text import plain_email
from apps.sending import blocklists, system
from apps.sending.forms import (
    MailboxForm,
    ReturnsForm,
    ServerForm,
    ServerTestForm,
    WatchedIPForm,
)
from apps.sending.mail import Email, build
from apps.sending.models import Domain, SendingServer, SystemEmail, WatchedIP
from apps.sending.providers import SendError, connect


def servers(request):
    counts = dict(Domain.all_objects.order_by().values_list("server").annotate(n=Count("pk")))
    rows = list(SendingServer.objects.all())
    for server in rows:
        server.domain_count = counts.get(server.pk, 0)
    return render(
        request, "console/servers.html", {"servers": rows, "mail_ready": system.is_ready()}
    )


def server_edit(request, pk=None, kind=None):
    server = get_object_or_404(SendingServer, pk=pk) if pk else None
    kind = server.kind if server else kind
    if kind not in SendingServer.Kind:
        raise Http404
    in_use = bool(server and Domain.all_objects.filter(server=server).exists())
    first = {} if server else {"is_default": not SendingServer.objects.exists()}
    form = ServerForm(
        request.POST or None, instance=server, kind=kind, in_use=in_use, initial=first
    )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if form.instance.is_default:
                SendingServer.objects.exclude(pk=form.instance.pk).update(is_default=False)
            form.save()
        messages.success(request, f"{form.instance} saved. Send a test to make sure it works.")
        return redirect("console:server_test", form.instance.pk)
    label = SendingServer.Kind(kind).label
    return render(
        request, "console/server_form.html", {"form": form, "server": server, "label": label}
    )


def server_returns(request, pk):
    server = get_object_or_404(SendingServer, pk=pk)
    form = ReturnsForm(request.POST or None, instance=server)
    if request.method == "POST" and form.is_valid():
        try:
            if form.instance.inbox_host:
                check_inbox(form.instance)
        except InboxError as error:
            form.add_error(None, str(error))
        else:
            moved = {"inbox_host", "inbox_username"} & set(form.changed_data)
            form.instance.inbox_mark = "" if moved else form.instance.inbox_mark
            form.instance.inbox_problem = ""
            form.save()
            messages.success(request, "Saved.")
            return redirect("console:servers")
    hook = settings.SITE_URL + reverse("campaigns:amazon", args=[pk])
    return render(
        request, "console/server_returns.html", {"form": form, "server": server, "hook": hook}
    )


def server_test(request, pk):
    server = get_object_or_404(SendingServer, pk=pk)
    form = ServerTestForm(request.POST or None, initial={"to": request.user.email})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        subject, text = "Sending server test", f"{server} can send emails."
        email = Email(data["to"], subject, text, plain_email(subject, text))
        raw = build(email, from_name=product_name(), from_email=data["from_email"])
        try:
            with connect(server) as send:
                send(raw, data["from_email"], data["to"], "")
        except SendError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Sent to {data['to']}. Check the spam folder too.")
            return redirect("console:servers")
    return render(request, "console/server_test.html", {"form": form, "server": server})


def mailbox(request):
    """Where forgotten passwords are sent from. Saved only when a test through it works."""
    saved = SystemEmail.current()
    form = MailboxForm(request.POST or None, instance=saved, initial={"to": request.user.email})
    if request.method == "POST" and form.is_valid():
        to = form.cleaned_data["to"]
        text = f"{product_name()} can send password emails from this address."
        try:
            system.deliver(form.instance, [EmailMessage("Password email test", text, to=[to])])
        except system.NotSent as error:
            form.add_error(None, f"Not saved, because the test did not work. {error}")
        else:
            form.save()
            messages.success(request, f"Saved. A test went to {to}. Check the spam folder too.")
            return redirect("console:mailbox")
    return render(request, "console/mailbox.html", {"form": form, "is_saved": bool(saved)})


# --- IP health --------------------------------------------------------------


def ip_health(request):
    """The addresses our emails come from, and what the public spam lists say about them."""
    form = WatchedIPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.instance.is_manual = True
        form.save()
        blocklists.check_all()
        messages.success(request, f"{form.instance} is added and checked.")
        return redirect("console:ip_health")
    rows = blocklists.watched()
    context = {
        "form": form,
        "rows": rows,
        "lists": blocklists.LISTS,
        "listed": sum(bool(row.listed_since) for row in rows),
        "checked_at": max((row.checked_at for row in rows if row.checked_at), default=None),
    }
    return render(request, "console/ip_health.html", context)


@require_POST
def ip_check(request):
    last = WatchedIP.objects.order_by("-checked_at").exclude(checked_at=None).first()
    if last and timezone.now() - last.checked_at < timedelta(seconds=30):
        messages.info(request, "Checked a moment ago. Wait half a minute before you ask again.")
    else:
        blocklists.check_all()
        messages.success(request, "Checked.")
    return redirect("console:ip_health")


@require_POST
def ip_remove(request, pk):
    """Root stops watching an address. One a server uses comes back at the next check."""
    ip = get_object_or_404(WatchedIP, pk=pk, is_manual=True)
    ip.delete()
    messages.success(request, f"{ip} is no longer watched.")
    return redirect("console:ip_health")
