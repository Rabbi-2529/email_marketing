"""Turning automations on and off, and events from a shop or app."""

from datetime import timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.billing.usage import require_room
from apps.campaigns import services as campaigns
from apps.campaigns.links import links_in
from apps.campaigns.models import Campaign, Recipient
from apps.sending.mail import CannotSend, check_sender
from apps.templates_lib.models import EmailTemplate
from apps.templates_lib.services import Draft, last_address
from apps.templates_lib.starters import starter

from .models import Automation, Journey, Step
from .recipes import RECIPES

Trigger, State, Kind = Automation.Trigger, Journey.Status, Step.Kind
CART, ORDER = "cart_updated", "order_placed"  # what a shop tells us
CART_DETAILS = ["cart_id", "cart_total", "cart_items"]
ONE_CART = timedelta(days=1)  # at most one series about carts a day


class AutomationError(Exception):
    """The message is written for the person using the panel."""


@transaction.atomic
def make(company, recipe, by):
    """A new automation, with its steps and emails ready to change."""
    require_room(company, "automations")
    spec = RECIPES[recipe]
    last = Campaign.objects.exclude(sender=None).first()
    automation = Automation.objects.create(
        name=spec["name"],
        trigger=spec["trigger"],
        columns=CART_DETAILS if spec["trigger"] == Trigger.CART else [],
        ends_on=ORDER if spec["trigger"] == Trigger.CART else "",
        sender=last.sender if last else None,
        by=by,
    )
    for place, (kind, value) in enumerate(spec["steps"], 1):
        step = Step(automation=automation, place=place, kind=kind)
        if kind == Kind.WAIT:
            step.minutes = value
        elif kind == Kind.ONLY:
            step.test = value
        elif kind == Kind.EMAIL:
            step.email = own_email(automation, by, starter=value)
        step.save()
    return automation


def own_email(automation, by, starter=None, template=None):
    """A copy that belongs to one step, so changing it changes nothing else."""
    if template:
        kind, words = template.kind, (template.subject, template.preheader, template.design)
    else:
        kind = starter if isinstance(starter, str) else starter["kind"]
        words = _written(kind, {} if isinstance(starter, str) else starter)
    subject, preheader, design = words
    return EmailTemplate.objects.create(
        name=(subject or automation.name)[:100],
        kind=kind,
        subject=subject,
        preheader=preheader,
        design=design,
        columns=automation.columns,
        is_quick=True,
        by=by,
    )


def _written(kind, changes):
    """A ready email with the words of a recipe, and the company's own address."""
    subject, preheader, design = starter(kind)
    address = last_address()
    for block in design["blocks"]:
        if block["type"] == "footer":
            block["address"] = address
        if block["type"] in changes.get("blocks", {}):
            block.update(changes["blocks"][block["type"]])
    without = changes.get("without", ())
    design["blocks"] = [b for b in design["blocks"] if b["type"] not in without]
    return changes.get("subject", subject), changes.get("preheader", preheader), design


# --- On and off -------------------------------------------------------------


def _draft(company, automation, email):
    return Draft(company, email.design, email.subject, email.preheader, automation.columns)


def review(company, automation):
    """What stands in the way of turning it on."""
    stops, steps = [], list(automation.steps.select_related("email", "tag"))
    kind = automation.trigger
    missing = {
        Trigger.LIST: (automation.group_id, "Choose which group starts it."),
        Trigger.TAG: (automation.tag_id, "Choose which tag starts it."),
        Trigger.DATE: (automation.field_id, "Choose which date field starts it."),
        Trigger.EVENT: (automation.event, "Give the event a name."),
    }
    if kind in missing and not missing[kind][0]:
        stops.append(missing[kind][1])
    if automation.sender is None:
        stops.append("Choose a sender email.")
    else:
        try:
            check_sender(company, automation.sender)
        except CannotSend as error:
            stops.append(str(error))
    emails, waited = 0, False
    for number, step in enumerate(steps, 1):
        where = f"Step {number}"
        if step.kind == Kind.EMAIL:
            emails, waited = emails + 1, False
            if step.email is None:
                stops.append(f"{where}: the email was deleted. Remove this step.")
            else:
                problems = _draft(company, automation, step.email).problems
                stops += [f"{where}: {problem['text']}" for problem in problems]
        elif step.kind == Kind.WAIT:
            waited = waited or step.minutes > 0
        elif step.kind == Kind.TAG and step.tag is None:
            stops.append(f"{where}: the tag was deleted. Remove this step.")
        elif step.kind == Kind.ONLY and not (emails and waited):
            stops.append(f"{where}: put an email and a wait before it, so people have time.")
    if not emails:
        stops.append("Add at least one email.")
    return list(dict.fromkeys(stops))


@transaction.atomic
def turn_on(company, automation, by):
    """Also used to put changed emails into service."""
    automation = Automation.objects.select_for_update().get(pk=automation.pk)
    if stops := review(company, automation):
        raise AutomationError(stops[0])
    for step in automation.steps.filter(kind=Kind.EMAIL).select_related("email", "campaign"):
        _publish(company, automation, step, by)
    if not automation.is_on:
        # People who came while it was off are not caught up with.
        Automation.objects.filter(pk=automation.pk).update(
            is_on=True, on_since=timezone.now(), checked_at=timezone.now()
        )
        for campaign in _campaigns(automation, Campaign.Status.PAUSED):
            try:
                campaigns.resume(company, campaign)
            except campaigns.CampaignError as error:
                raise AutomationError(str(error)) from None


def _publish(company, automation, step, by):
    draft = _draft(company, automation, step.email)
    campaign = step.campaign or Campaign(
        is_auto=True, status=Campaign.Status.SENT, started_at=timezone.now(), by=by
    )
    is_new = campaign.pk is None
    if is_new:
        campaign.name = f"{automation.name}: {draft.subject}"[:100]
        campaign.save()
    # Emails already sent point at links by number, so new links only ever go at the end.
    links = list(dict.fromkeys([*campaign.links, *links_in(draft.compile())]))
    Campaign.objects.filter(pk=campaign.pk).update(
        name=f"{automation.name}: {draft.subject}"[:100],
        sender=automation.sender,
        columns=automation.columns,
        subject=draft.subject,
        preheader=draft.preheader,
        design=draft.design,
        links=links,
        approved_by=by,
    )
    Step.objects.filter(pk=step.pk).update(campaign=campaign, published=step.email.revision)


def _campaigns(automation, *states):
    return Campaign.objects.filter(step__automation=automation, status__in=states).select_related(
        "sender__domain__server"
    )


@transaction.atomic
def turn_off(automation):
    """Everyone keeps their place, and goes on when it is turned on again."""
    Automation.objects.select_for_update().get(pk=automation.pk)
    Automation.objects.filter(pk=automation.pk).update(is_on=False)
    for campaign in _campaigns(automation, Campaign.Status.SENDING):
        campaigns.pause(campaign)


@transaction.atomic
def clear(automation, reason="Stopped by you"):
    """Nobody on the way gets anything more."""
    Automation.objects.select_for_update().get(pk=automation.pk)
    _drop_waiting(Recipient.objects.filter(campaign__step__automation=automation), reason)
    return automation.journeys.filter(status=State.ACTIVE).update(
        status=State.LEFT, step=None, reason=reason, updated_at=timezone.now()
    )


def _drop_waiting(recipients, reason):
    recipients.filter(status=Recipient.Status.WAITING).update(
        status=Recipient.Status.SKIPPED, error=reason
    )


@transaction.atomic
def remove(automation):
    """The emails that went out stay in the reports."""
    turn_off(automation)
    clear(automation, "The automation was deleted")
    EmailTemplate.objects.filter(step__automation=automation).delete()
    automation.delete()


@transaction.atomic
def remove_step(step):
    """People about to take this step take the one after it."""
    after = step.automation.steps.filter(place__gt=step.place).first()
    waiting = Journey.objects.filter(step=step, status=State.ACTIVE)
    if after:
        waiting.update(step=after)
    else:
        waiting.update(step=None, status=State.DONE)
    email = step.email
    step.delete()
    if email:
        email.delete()


@transaction.atomic
def move_step(step, up):
    steps = list(step.automation.steps.all())
    here = steps.index(step)
    there = here - 1 if up else here + 1
    if 0 <= there < len(steps):
        steps[here], steps[there] = steps[there], steps[here]
    for place, one in enumerate(steps, 1):
        Step.objects.filter(pk=one.pk).update(place=place)


# --- Events -----------------------------------------------------------------


@transaction.atomic
def record(contact, event, values):
    """Something happened in the company's shop or app. Returns how many automations it
    started, moved or ended."""
    now, touched = timezone.now(), 0
    type(contact).objects.select_for_update().get(pk=contact.pk)  # one event at a time
    for automation in Automation.objects.filter(is_on=True, ends_on=event).exclude(ends_on=""):
        active = automation.journeys.filter(contact=contact, status=State.ACTIVE)
        turns = list(active.values_list("turn", flat=True))
        touched += active.update(
            status=State.DONE, step=None, reason=f"Ended by {event}", updated_at=now
        )
        _drop_waiting(
            Recipient.objects.filter(
                campaign__step__automation=automation, email=contact.email, turn__in=turns
            ),
            f"Ended by {event}",
        )
    starts = {"trigger": Trigger.CART} if event == CART else {
        "trigger": Trigger.EVENT, "event": event
    }  # fmt: skip
    for automation in Automation.objects.filter(is_on=True, **starts):
        touched += _start(automation, contact, values, now)
    return touched


def _start(automation, contact, values, now):
    mine = automation.journeys.filter(contact=contact)
    own = {key: str(value) for key, value in values.items() if key in automation.columns}
    first = automation.steps.first()
    last = mine.order_by("-turn").first()
    if last and last.status == State.ACTIVE:
        changes = {"values": own}
        is_cart = automation.trigger == Trigger.CART
        emailed = Recipient.objects.filter(
            campaign__step__automation=automation, email=contact.email, turn=last.turn
        ).exists()
        if is_cart and not emailed:
            changes |= {"step": first, "due_at": now}  # the wait begins again with every change
        mine.filter(pk=last.pk).update(updated_at=now, **changes)
        return 1
    if last and automation.trigger == Trigger.CART and last.created_at > now - ONE_CART:
        return 0
    if first is None or not type(contact).objects.filter(pk=contact.pk).sendable().exists():
        return 0
    turn = (mine.aggregate(most=Max("turn"))["most"] or 0) + 1
    Journey.objects.create(
        automation=automation, contact=contact, turn=turn, step=first, due_at=now, values=own
    )
    return 1
