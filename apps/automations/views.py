from django.contrib import messages
from django.db.models import Count, Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.billing.access import LimitReached
from apps.billing.usage import room
from apps.campaigns.models import Recipient
from apps.templates_lib.models import EmailTemplate

from . import services
from .forms import STEP_FORMS, AutomationForm
from .models import Automation, Journey, Step
from .recipes import RECIPES

Kind = Step.Kind


def automations(request):
    journeys = {
        f"{name}": Count("journeys", filter=Q(journeys__status=name)) for name in Journey.Status
    }
    context = {
        "rows": Automation.objects.annotate(**journeys).select_related("group", "tag", "field"),
        "left": room(request.company, "automations"),
    }
    return render(request, "automations/list.html", context)


def add(request):
    if request.method == "POST":
        recipe = request.POST.get("recipe")
        if recipe not in RECIPES:
            raise Http404
        try:
            automation = services.make(request.company, recipe, request.user)
        except LimitReached as error:
            messages.error(request, str(error))
            return redirect("automations:automations")
        return redirect("automations:settings", automation.pk)
    return render(request, "automations/add.html", {"recipes": RECIPES.items()})


def automation_detail(request, pk):
    automation = get_object_or_404(
        Automation.objects.select_related("group", "tag", "field", "sender__domain__server"), pk=pk
    )
    steps = list(automation.steps.select_related("email", "campaign", "tag"))
    done = {
        row["campaign__step"]: row
        for row in Recipient.objects.filter(campaign__step__automation=automation)
        .order_by()
        .values("campaign__step")
        .annotate(
            sent=Count("pk", filter=Q(status=Recipient.Status.SENT)),
            opened=Count("opened_at"),
            clicked=Count("clicked_at"),
        )
    }
    waiting = dict(
        automation.journeys.filter(status="active")
        .order_by()
        .values_list("step")
        .annotate(n=Count("pk"))
    )
    for step in steps:
        step.numbers, step.here = done.get(step.pk), waiting.get(step.pk, 0)
        step.is_changed = bool(
            step.email and step.campaign and step.published != step.email.revision
        )
    context = {
        "automation": automation,
        "steps": steps,
        "stops": services.review(request.company, automation),
        "is_changed": automation.is_on and any(step.is_changed for step in steps),
        "notes": {s.campaign.note for s in steps if s.campaign and s.campaign.status == "paused"}
        if automation.is_on
        else (),
        "counts": automation.journeys.aggregate(
            **{f"{name}": Count("pk", filter=Q(status=name)) for name in Journey.Status}
        ),
        "people": automation.journeys.select_related("contact", "step")[:10],
        "kinds": Kind.choices,
    }
    return render(request, "automations/detail.html", context)


def settings(request, pk):
    automation = get_object_or_404(Automation, pk=pk)
    if automation.is_on:
        return _off_first(request, pk)
    form = AutomationForm(request.POST or None, instance=automation)
    if request.method == "POST" and form.is_valid():
        form.save()
        EmailTemplate.objects.filter(step__automation=automation).update(columns=automation.columns)
        return redirect("automations:automation", pk)
    return render(request, "automations/settings.html", {"form": form, "automation": automation})


def _off_first(request, pk):
    messages.info(request, "Turn it off first. Everyone in it keeps their place.")
    return redirect("automations:automation", pk)


def step_form(request, pk=None, step_pk=None, kind=None):
    """Add a step to automation `pk`, or change step `step_pk`."""
    if step_pk:
        step = get_object_or_404(Step.objects.select_related("automation"), pk=step_pk)
        if step.kind == Kind.EMAIL:
            if step.email_id:
                return redirect("emails:edit", step.email_id)
            return redirect("automations:automation", step.automation_id)
    else:
        if kind not in STEP_FORMS:
            raise Http404
        step = Step(automation=get_object_or_404(Automation, pk=pk), kind=kind)
    automation = step.automation
    if automation.is_on:
        return _off_first(request, automation.pk)
    form = STEP_FORMS[step.kind](request.POST or None, step=step)
    if request.method == "POST" and form.is_valid():
        if step.kind == Kind.EMAIL:
            start = form.cleaned_data["start"]
            source = (
                {"template": get_object_or_404(EmailTemplate, pk=start)}
                if start.isdecimal()
                else {"starter": start}
            )
            step.email = services.own_email(automation, request.user, **source)
        else:
            form.apply(step)
        if step.pk is None:
            step.place = (automation.steps.aggregate(m=Max("place"))["m"] or 0) + 1
        step.save()
        if step.kind == Kind.EMAIL:
            return redirect("emails:edit", step.email_id)
        return redirect("automations:automation", automation.pk)
    context = {"form": form, "automation": automation, "title": Kind(step.kind).label}
    return render(request, "automations/step.html", context)


def _step(request, pk):
    step = get_object_or_404(Step.objects.select_related("automation", "email"), pk=pk)
    return step, step.automation.is_on


@require_POST
def step_delete(request, pk):
    step, is_on = _step(request, pk)
    if is_on:
        return _off_first(request, step.automation_id)
    services.remove_step(step)
    return redirect("automations:automation", step.automation_id)


@require_POST
def step_move(request, pk):
    step, is_on = _step(request, pk)
    if is_on:
        return _off_first(request, step.automation_id)
    services.move_step(step, up=request.POST.get("up") == "1")
    return redirect("automations:automation", step.automation_id)


@require_POST
def turn_on(request, pk):
    automation = get_object_or_404(Automation, pk=pk)
    try:
        services.turn_on(request.company, automation, request.user)
    except services.AutomationError as error:
        messages.error(request, str(error))
    else:
        done = "The new version is in use." if automation.is_on else "It is on."
        messages.success(request, done)
    return redirect("automations:automation", pk)


@require_POST
def turn_off(request, pk):
    services.turn_off(get_object_or_404(Automation, pk=pk))
    messages.success(request, "It is off. Everyone in it keeps their place.")
    return redirect("automations:automation", pk)


@require_POST
def clear(request, pk):
    number = services.clear(get_object_or_404(Automation, pk=pk))
    messages.success(request, f"Stopped for {number:,} {'person' if number == 1 else 'people'}.")
    return redirect("automations:automation", pk)


@require_POST
def delete(request, pk):
    automation = get_object_or_404(Automation, pk=pk)
    services.remove(automation)
    messages.success(request, f"{automation.name} deleted.")
    return redirect("automations:automations")
