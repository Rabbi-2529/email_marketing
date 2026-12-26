"""What people do with an email after it left, and stopping senders who do harm."""

import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.billing.models import SubscriptionEvent
from apps.contacts.models import Suppression
from apps.contacts.services import block
from apps.sending.models import Hold

from .models import Campaign, Event, Recipient

Kind = Event.Kind

# Limits above which inboxes start to refuse a sender. See docs/PLAN.md.
ENOUGH = 100  # with fewer emails a percentage says nothing
MOST_BOUNCES = 0.05
MOST_COMPLAINTS = 0.003
FEWEST_COMPLAINTS = 3

# Mail scanners follow every link the moment an email arrives. Gmail's picture proxy is not one:
# it fetches a picture when the person opens the email.
MACHINES = re.compile(
    r"bot\b|crawl|spider|scan|preview|curl|wget|python|java/|go-http|headless|barracuda|"
    r"mimecast|proofpoint|safelinks|symantec|fireeye|trendmicro|slurp",
    re.IGNORECASE,
)
TOO_FAST = timedelta(seconds=3)

GONE = re.compile(
    r"\b5\.1\.(?:0|1|2|3|6|10)\b|\b5\.2\.1\b|\b5\.4\.4\b|user unknown|unknown user|no such user|"
    r"no such recipient|no such mailbox|does ?n[o'\u2019]t exist|does not exist|"
    r"mailbox (?:not found|unavailable)|invalid (?:recipient|mailbox)|"
    r"(?:account|mailbox|address) (?:is |has been )?(?:disabled|deactivated|closed)|"
    r"recipient (?:not found|unknown)|unknown recipient|domain not found|host not found",
    re.IGNORECASE,
)
# A refusal because of who we are says nothing about the address.
OUR_FAULT = re.compile(
    r"\b5\.7\.\d+|spam|blocked|blacklist|blocklist|reputation|policy", re.IGNORECASE
)


def is_gone(text):
    """Does this answer mean the address will never work?"""
    return bool(GONE.search(text)) and not OUR_FAULT.search(text)


def is_machine(request, person):
    agent = request.headers.get("User-Agent", "").strip()
    # Apple Mail loads every picture by itself, and calls itself only this.
    if request.method == "HEAD" or agent in ("", "Mozilla/5.0") or MACHINES.search(agent):
        return True
    return person.sent_at is None or timezone.now() - person.sent_at < TOO_FAST


def _event(person, kind, **values):
    """Returns whether it is the first time."""
    event = Event(campaign_id=person.campaign_id, recipient=person, kind=kind, **values)
    try:
        with transaction.atomic():
            event.save()
    except IntegrityError:
        return False
    return True


def _first(person, **times):
    for name, moment in times.items():
        Recipient.objects.filter(pk=person.pk, **{name: None}).update(**{name: moment})


def record_open(person, machine):
    _event(person, Kind.OPEN, is_machine=machine)
    if not machine:
        Recipient.objects.filter(pk=person.pk).update(opens=F("opens") + 1)
        _first(person, opened_at=timezone.now())


def record_click(person, number, machine):
    _event(person, Kind.CLICK, link=number, is_machine=machine)
    if not machine:
        now = timezone.now()
        Recipient.objects.filter(pk=person.pk).update(clicks=F("clicks") + 1)
        # Whoever clicked has opened it, even when pictures were off.
        _first(person, clicked_at=now, opened_at=now)


def unsubscribe(person):
    note = f"From campaign: {person.campaign.name}"[:200]
    block([person.email], Suppression.Reason.UNSUBSCRIBED, note)
    _event(person, Kind.UNSUBSCRIBE)
    _first(person, unsubscribed_at=timezone.now())


def subscribe_again(person):
    """The person changed their mind. Other reasons for a block stay."""
    unsubscribed = Suppression.Reason.UNSUBSCRIBED
    Suppression.objects.filter(email=person.email, reason=unsubscribed).delete()
    Event.objects.filter(recipient=person, kind=Kind.UNSUBSCRIBE).delete()
    Recipient.objects.filter(pk=person.pk).update(unsubscribed_at=None)


def record_bounce(person, text, gone):
    """It came back. Only an address that will never work is blocked: a full mailbox may be
    empty again next week."""
    _event(person, Kind.BOUNCE, detail=text[:300])
    _first(person, bounced_at=timezone.now())
    if gone:
        block([person.email], Suppression.Reason.BOUNCED, text[:200])


def record_complaint(person):
    _event(person, Kind.COMPLAINT)
    _first(person, complained_at=timezone.now())
    # Stronger than an unsubscribe, which the person could undo from an old email.
    Suppression.objects.filter(
        email=person.email, reason__in=(Suppression.Reason.UNSUBSCRIBED, *Suppression.REMOVABLE)
    ).delete()
    block([person.email], Suppression.Reason.COMPLAINED, "Reported by their inbox")


def check_health(campaign_id):
    """Stop the company if this campaign does harm. Once per campaign: when root lifts the
    stop, root has seen this one."""
    campaign = Campaign.objects.get(pk=campaign_id)
    if campaign.was_stopped_for_harm:
        return False
    found = campaign.recipients.aggregate(
        out=Count("pk", filter=Q(status=Recipient.Status.SENT) | Q(bounced_at__isnull=False)),
        bounced=Count("pk", filter=Q(bounced_at__isnull=False)),
        complained=Count("pk", filter=Q(complained_at__isnull=False)),
    )
    if found["out"] < ENOUGH:
        return False
    if found["bounced"] > MOST_BOUNCES * found["out"]:
        share = f"{100 * found['bounced'] / found['out']:.1f}% of the emails bounced"
    elif found["complained"] >= max(FEWEST_COMPLAINTS, MOST_COMPLAINTS * found["out"]):
        share = f"{found['complained']} of {found['out']:,} people marked it as spam"
    else:
        return False
    reason = f"Sending was stopped: in “{campaign.name}”, {share}."
    with transaction.atomic():
        if not Campaign.objects.filter(pk=campaign.pk, was_stopped_for_harm=False).update(
            was_stopped_for_harm=True
        ):
            return False
        Campaign.objects.filter(
            pk=campaign.pk, status__in=(Campaign.Status.PREPARING, Campaign.Status.SENDING)
        ).update(status=Campaign.Status.PAUSED, note=f"{reason} Contact support.")
        if not Hold.objects.filter(lifted_at=None).exists():
            Hold.objects.create(reason=reason)
            SubscriptionEvent.objects.create(text=reason)
    return True
