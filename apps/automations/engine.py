"""Moving people through automations.

An email step does not send. It puts the person on the list of the campaign behind the step,
and the campaign engine does the rest, with all its rules: nobody twice, limits, speed, blocked
addresses, tracking and the brake.
"""

import logging
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from apps.billing.access import access_for
from apps.billing.usage import room
from apps.campaigns import services as campaigns
from apps.campaigns.engine import add_people
from apps.campaigns.models import Campaign, Recipient
from apps.contacts.models import Contact, ListMember, Suppression, TagMember
from apps.contacts.services import join
from apps.core.jobs import company_job

from .models import Automation, Journey, Step

logger = logging.getLogger(__name__)

BATCH = 500
OVERLAP = timedelta(minutes=10)  # rows can become visible a little after their own time
Trigger, State = Automation.Trigger, Journey.Status


@company_job
def run(company):
    """Every minute, for companies with an automation that is on."""
    if not access_for(company).can_write:
        return
    for pk in Automation.objects.filter(is_on=True).values_list("pk", flat=True):
        try:
            enter(pk)
            while advance(pk):
                pass
            wake(company, pk)
        except Exception:  # one broken automation must not hold up the others
            logger.exception("Automation %s", pk)


# --- 1. Who starts ----------------------------------------------------------


def _locked(pk):
    """The lock makes sure two workers never move the same people."""
    return Automation.objects.select_for_update().filter(pk=pk, is_on=True).first()


@transaction.atomic
def enter(pk):
    automation = _locked(pk)
    if automation is None:
        return
    now = timezone.now()
    first = automation.steps.first()
    if first:
        for contacts, turn in _newcomers(automation, automation.checked_at or now, now):
            known = automation.journeys.filter(turn=turn).values("contact_id")
            ids = contacts.sendable().exclude(pk__in=known).values_list("pk", flat=True)
            Journey.objects.bulk_create(
                [
                    Journey(automation=automation, contact_id=i, turn=turn, step=first, due_at=now)
                    for i in ids
                ],
                ignore_conflicts=True,
                batch_size=1000,
            )
    Automation.objects.filter(pk=pk).update(checked_at=now)


def _newcomers(automation, since, now):
    """[(contacts, turn)] of everyone whose moment came since the last look."""
    kind, start = automation.trigger, since - OVERLAP
    if automation.on_since:
        start = max(start, automation.on_since)
    if kind in (Trigger.LIST, Trigger.TAG):
        model, group = (
            (ListMember, automation.group_id)
            if kind == Trigger.LIST
            else (TagMember, automation.tag_id)
        )
        rows = model.objects.filter(group_id=group, created_at__gte=start)
        if not automation.with_imports:
            rows = rows.filter(is_import=False)
        return [(Contact.objects.filter(pk__in=rows.values("contact_id")), 0)]
    if kind == Trigger.CONTACT:
        rows = Contact.objects.filter(created_at__gte=start)
        if not automation.with_imports:
            rows = rows.exclude(source=Contact.Source.IMPORT)
        return [(rows, 0)]
    if kind == Trigger.DATE and automation.field_id:
        return list(_anniversaries(automation, since, now))
    return []  # events come through services.record


def _anniversaries(automation, since, now):
    """Once a day at the chosen hour. After a short outage, the missed days too."""
    today = timezone.localtime(now).date()
    for back in range(2, -1, -1):
        day = today - timedelta(days=back)
        moment = timezone.make_aware(datetime.combine(day, time(automation.at_hour)))
        if not since < moment <= now:
            continue
        date = day + timedelta(days=automation.days_before)
        name = f"data__{automation.field.key}__endswith"
        yield Contact.objects.filter(**{name: f"-{date:%m-%d}"}), date.year
        if (date.month, date.day) == (2, 28) and (date + timedelta(days=1)).day == 1:
            yield Contact.objects.filter(**{name: "-02-29"}), date.year


# --- 2. The next step -------------------------------------------------------


@transaction.atomic
def advance(pk):
    """Move everyone who is due, one batch at a time. Returns whether there may be more."""
    automation = _locked(pk)
    if automation is None:
        return False
    now = timezone.now()
    due = automation.journeys.filter(status=State.ACTIVE, due_at__lte=now).order_by("due_at", "pk")
    rows = list(due.select_related("contact")[:BATCH])
    if not rows:
        return False
    steps = list(automation.steps.select_related("campaign"))
    places = {step.pk: i for i, step in enumerate(steps)}
    blocked = set(
        Suppression.objects.filter(email__in=[r.contact.email for r in rows]).values_list(
            "email", flat=True
        )
    )
    mail, tags = {}, {}
    for row in rows:
        if row.contact.email in blocked:
            row.status, row.reason = State.LEFT, "Unsubscribed or blocked"
            continue
        _walk(row, steps, places.get(row.step_id, len(steps)), now, mail, tags)
    for campaign, people in mail.items():
        add_people(campaign, people)
    for tag_id, contacts in tags.items():
        join(TagMember, contacts, [tag_id])
    Journey.objects.bulk_update(
        rows, ["step", "due_at", "status", "reason", "updated_at"], batch_size=200
    )
    return len(rows) == BATCH


def _walk(row, steps, place, now, mail, tags):
    """Take steps until the person has to wait, or is through."""
    row.updated_at = now
    while place < len(steps):
        step = steps[place]
        place += 1
        if step.kind == Step.Kind.EMAIL:
            mail.setdefault(step.campaign, []).append(
                Recipient(
                    campaign=step.campaign,
                    contact=row.contact,
                    email=row.contact.email,
                    turn=row.turn,
                    values=row.values,
                    variant="",
                )
            )
        elif step.kind == Step.Kind.TAG and step.tag_id:
            tags.setdefault(step.tag_id, []).append(row.contact_id)
        elif step.kind == Step.Kind.ONLY and not _passes(row, step, steps[: place - 1]):
            row.status, row.step = State.LEFT, None
            row.reason = "Condition not met"
            return
        elif step.kind == Step.Kind.WAIT and step.minutes:
            row.step = steps[place] if place < len(steps) else None
            # Counted from when they were due, unless we are far behind: two emails that should
            # be days apart must not arrive together after an outage.
            start = row.due_at if now - row.due_at < timedelta(hours=1) else now
            row.due_at = start + timedelta(minutes=step.minutes)
            if row.step:
                return
    row.status, row.step = State.DONE, None


def _passes(row, step, before):
    last = next((s for s in reversed(before) if s.kind == Step.Kind.EMAIL), None)
    if last is None:
        return True
    did = Recipient.objects.filter(
        campaign=last.campaign_id, email=row.contact.email, turn=row.turn
    ).exclude(**{f"{step.test.removeprefix('not_')}_at": None})
    return did.exists() != step.test.startswith("not_")


# --- 3. Carrying on after a pause -------------------------------------------


def wake(company, pk):
    """An ordinary campaign waits for a person when the emails of the month are used up. An
    automation looks again every hour by itself."""
    waiting = Campaign.objects.filter(
        step__automation=pk, status=Campaign.Status.PAUSED, was_stopped_for_harm=False,
        updated_at__lte=timezone.now() - timedelta(hours=1),
    )  # fmt: skip
    for campaign in waiting.select_related("sender__domain__server"):
        Campaign.objects.filter(pk=campaign.pk).update(updated_at=timezone.now())
        if room(company, "emails") == 0:
            continue
        try:
            campaigns.resume(company, campaign)
        except campaigns.CampaignError as error:
            Campaign.objects.filter(pk=campaign.pk).update(note=str(error)[:300])
