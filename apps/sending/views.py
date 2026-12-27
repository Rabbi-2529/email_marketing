from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.billing.access import LimitReached
from apps.core.text import plain_email

from . import domains as service
from .dnscheck import records_for
from .forms import DomainForm, SenderForm, TestForm
from .mail import CannotSend, Email, send_message
from .models import Domain, Message, Sender


def sending(request):
    return render(
        request,
        "sending/home.html",
        {
            "domains": Domain.objects.select_related("server"),
            "senders": Sender.objects.select_related("domain__server"),
            "sent": Message.objects.filter(kind=Message.Kind.TEST)[:10],
            "has_server": service.default_server() is not None,
        },
    )


def domain_add(request):
    form = DomainForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            domain = service.add_domain(request.company, form.cleaned_data["name"])
        except (service.DomainError, LimitReached) as error:
            form.add_error("name", str(error))
        else:
            return redirect("sending:domain", domain.pk)
    return render(request, "sending/form.html", {"form": form, "title": "Add domain"})


def domain_detail(request, pk):
    domain = get_object_or_404(Domain.objects.select_related("server"), pk=pk)
    records = [(r, domain.checks.get(r.key, {})) for r in records_for(domain)]
    return render(request, "sending/domain.html", {"domain": domain, "records": records})


@require_POST
def domain_check(request, pk):
    domain = service.check_domain(get_object_or_404(Domain.objects.select_related("server"), pk=pk))
    if domain.is_ready and not domain.failing_since:
        messages.success(request, f"{domain} is ready for sending.")
    elif not domain.problem:
        messages.info(request, "Not everything is there yet. DNS changes can take a few hours.")
    return redirect("sending:domain", pk)


@require_POST
def domain_delete(request, pk):
    domain = get_object_or_404(Domain.objects.select_related("server"), pk=pk)
    service.remove_domain(domain)
    messages.success(request, f"{domain.name} removed.")
    return redirect("sending:home")


def sender_form(request, pk=None):
    sender = get_object_or_404(Sender, pk=pk) if pk else None
    if not Domain.objects.exists():
        messages.info(request, "Add your domain first.")
        return redirect("sending:domain_add")
    form = SenderForm(request.POST or None, instance=sender)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{form.instance.email} saved.")
        return redirect("sending:home")
    domain = sender.domain if sender else Domain.objects.first()
    context = {"form": form, "sender": sender, "domain": domain}
    return render(request, "sending/sender_form.html", context)


@require_POST
def sender_delete(request, pk):
    sender = get_object_or_404(Sender, pk=pk)
    sender.delete()
    messages.success(request, f"{sender.email} removed.")
    return redirect("sending:home")


def sender_test(request, pk):
    sender = get_object_or_404(Sender.objects.select_related("domain__server"), pk=pk)
    form = TestForm(request.POST or None, initial={"to": request.user.email})
    if request.method == "POST" and form.is_valid():
        text = f"This is a test from {request.company}. If you can read it, sending works."
        subject = f"Test email from {sender.name}"
        email = Email(form.cleaned_data["to"], subject, text, plain_email(subject, text))
        try:
            message = send_message(
                request.company, sender, email, kind=Message.Kind.TEST, by=request.user
            )
        except (CannotSend, LimitReached) as error:
            form.add_error(None, str(error))
        else:
            if message.status == Message.Status.SENT:
                messages.success(request, f"Sent to {message.to}. Check the spam folder too.")
                return redirect("sending:home")
            form.add_error(None, message.error)
    return render(
        request, "sending/form.html", {"form": form, "title": f"Test {sender.email}", "send": True}
    )
