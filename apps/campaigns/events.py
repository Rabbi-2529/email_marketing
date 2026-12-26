"""What people do with an email after it left, and stopping senders who do harm."""

import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from apps.billing.models import SubscriptionEvent
from apps.contacts.models import Suppression
from apps.contacts.services import block
from apps.sending.models import Hold, Message
from apps.webhooks.outbox import notify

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


def about(person):
    """What a webhook is told about this email."""
    if isinstance(person, Message):
        message = {"id": person.uid, "reference": person.reference}
        return {"email": person.to, "message": message, "campaign": None}
    campaign = {"id": person.campaign_id, "name": person.campaign.name}
    return {"email": person.email, "message": None, "campaign": campaign}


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
    """Save when it happened first. Returns whether any of them is new."""
    rows = type(person).objects.filter(pk=person.pk)
    return any(
        [rows.filter(**{name: None}).update(**{name: moment}) for name, moment in times.items()]
    )


@transaction.atomic
def _happened(person, kind, hook_kind, detail=""):
    """Save it, and tell the company's webhooks the first time."""
    is_new = _first(person, **{f"{hook_kind}_at": timezone.now()})
    if isinstance(person, Recipient):  # single emails have no events of their own
        is_new = _event(person, kind, detail=detail[:300])
    if is_new:
        notify(hook_kind, about(person) | ({"detail": detail[:300]} if detail else {}))


def record_open(person, machine):
    is_new = _event(person, Kind.OPEN, is_machine=machine)
    if not machine:
        if is_new:
            notify("opened", about(person))
        Recipient.objects.filter(pk=person.pk).update(opens=F("opens") + 1)
        _first(person, opened_at=timezone.now())


def record_click(person, number, machine):
    is_new = _event(person, Kind.CLICK, link=number, is_machine=machine)
    if not machine:
        if is_new:
            notify("clicked", about(person) | {"link": person.campaign.links[number - 1]})
        now = timezone.now()
        Recipient.objects.filter(pk=person.pk).update(clicks=F("clicks") + 1)
        # Whoever clicked has opened it, even when pictures were off.
        _first(person, clicked_at=now, opened_at=now)


def unsubscribe(person):
    if isinstance(person, Message):
        note = f"From the email: {person.subject}"
    else:
        note = f"From campaign: {person.campaign.name}"
    block([person.email], Suppression.Reason.UNSUBSCRIBED, note[:200])
    _happened(person, Kind.UNSUBSCRIBE, "unsubscribed")


def subscribe_again(person):
    """The person changed their mind. Other reasons for a block stay."""
    unsubscribed = Suppression.Reason.UNSUBSCRIBED
    Suppression.objects.filter(email=person.email, reason=unsubscribed).delete()
    if isinstance(person, Recipient):
        Event.objects.filter(recipient=person, kind=Kind.UNSUBSCRIBE).delete()
    type(person).objects.filter(pk=person.pk).update(unsubscribed_at=None)


def record_bounce(person, text, gone):
    """It came back. Only an address that will never work is blocked: a full mailbox may be
    empty again next week."""
    _happened(person, Kind.BOUNCE, "bounced", text)
    if gone:
        block([person.email], Suppression.Reason.BOUNCED, text[:200])


def record_complaint(person):
    _happened(person, Kind.COMPLAINT, "complained")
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
    if not (share := _harm(found)):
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
        _hold(reason)
    return True


def _harm(found):
    """What is wrong, in words, or nothing."""
    if found["bounced"] > MOST_BOUNCES * found["out"]:
        return f"{100 * found['bounced'] / found['out']:.1f}% of the emails bounced"
    if found["complained"] >= max(FEWEST_COMPLAINTS, MOST_COMPLAINTS * found["out"]):
        return f"{found['complained']} of {found['out']:,} people marked it as spam"
    return ""


def _hold(reason):
    if not Hold.objects.filter(lifted_at=None).exists():
        Hold.objects.create(reason=reason)
        SubscriptionEvent.objects.create(text=reason)


def check_messages():
    """The same for emails through the API, over the last week, or since root last lifted a
    stop."""
    since = timezone.now() - timedelta(days=7)
    lifted = Hold.objects.exclude(lifted_at=None).aggregate(last=Max("lifted_at"))["last"]
    out = Q(status=Message.Status.SENT) | Q(bounced_at__isnull=False)
    found = Message.objects.filter(
        kind=Message.Kind.API, created_at__gte=max(since, lifted or since)
    ).aggregate(
        out=Count("pk", filter=out),
        bounced=Count("pk", filter=Q(bounced_at__isnull=False)),
        complained=Count("pk", filter=Q(complained_at__isnull=False)),
    )
    if found["out"] < ENOUGH or not (share := _harm(found)):
        return False
    with transaction.atomic():
        _hold(f"Sending was stopped: for emails sent through the API, {share}.")
    return True
