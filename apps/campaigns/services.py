"""Approving a campaign and changing its course."""

from collections import Counter
from urllib.parse import urlparse

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from apps.billing.access import access_for
from apps.billing.usage import room
from apps.companies.models import Company
from apps.contacts.models import Suppression
from apps.sending.mail import CannotSend, check_sender
from apps.templates_lib.details import sample_values
from apps.templates_lib.services import Draft

from . import engine
from .audience import AudienceError, audience_of
from .links import links_in
from .models import Campaign, Event, Recipient

State = Campaign.Status


class CampaignError(Exception):
    """The message is written for the person using the panel."""


def _draft_of(company, campaign):
    email = campaign.email
    return (
        Draft(company, email.design, email.subject, email.preheader, campaign.columns)
        if email
        else None
    )


def _second_of(company, campaign):
    """Version B of a test, as it is now. It takes from A whatever was not changed."""
    email = campaign.email_b or campaign.email
    subject = campaign.subject_b or (email.subject if campaign.email_b else campaign.email.subject)
    return Draft(company, email.design, subject, email.preheader, campaign.columns)


def sample(company, campaign):
    """An invented person, with the details the first one in the file has."""
    first = campaign.recipients.order_by("pk").first() if campaign.columns else None
    own = {key: value for key, value in (first.values or {}).items() if value} if first else {}
    return sample_values(company) | own


def _people(campaign):
    if campaign.is_direct:
        blocked = Suppression.objects.filter(email=OuterRef("email"))
        return campaign.recipients.filter(~Exists(blocked)).count()
    return audience_of(campaign).count()


def review(company, campaign):
    """What stands in the way, what to know, and how many people it goes to."""
    stops, notes, people = [], [], 0
    draft = _draft_of(company, campaign)
    if draft is None:
        stops.append("Choose a template.")
    else:
        stops += [problem["text"] for problem in draft.problems]
        if campaign.test_percent:
            second = _second_of(company, campaign)
            stops += [f"Version B: {problem['text']}" for problem in second.problems]
            if not access_for(company).has("ab_testing"):
                stops.append("Your package does not include A/B tests.")
            if (second.subject, second.design) == (draft.subject, draft.design):
                stops.append("Version A and B are the same. Change the subject or the template.")
    if campaign.sender is None:
        stops.append("Choose a From address.")
    else:
        try:
            check_sender(company, campaign.sender)
        except CannotSend as error:
            stops.append(str(error))
    try:
        people = _people(campaign)
        if not people:
            stops.append("Nobody would get this. The chosen people are blocked, or there are none.")
    except AudienceError as error:
        stops.append(str(error))
    left = room(company, "emails")
    if left is not None and people > left:
        stops.append(
            f"This goes to {people:,} people, but you have {left:,} emails left this month."
        )
    if urlparse(settings.SITE_URL).hostname in ("localhost", "127.0.0.1"):
        notes.append(
            "Links and pictures lead to this computer, so they only work here. Set SITE_URL to a "
            "public address before you email real people."
        )
    return {"stops": list(dict.fromkeys(stops)), "notes": notes, "people": people}


def approve(company, campaign, by, send_at=None):
    """Send now, or at a time. What was reviewed is copied, so that is what goes out."""
    if send_at and send_at <= timezone.now():
        raise CampaignError("Choose a time in the future.")
    found = review(company, campaign)
    if found["stops"]:
        raise CampaignError(found["stops"][0])
    draft = _draft_of(company, campaign)
    second = _second_of(company, campaign) if campaign.test_percent else None
    links = links_in(draft.compile()) if campaign.track else []
    if second and campaign.track:
        links = list(dict.fromkeys(links + links_in(second.compile())))
    with transaction.atomic():
        rows = Campaign.objects.filter(pk=campaign.pk, status=State.DRAFT)
        changed = rows.update(
            subject=draft.subject,
            preheader=draft.preheader,
            design=draft.design,
            links=links,
            subject_b=second.subject if second else "",
            preheader_b=second.preheader if second else "",
            design_b=second.design if second else {},
            approved_by=by,
            send_at=send_at,
            **({"status": State.SCHEDULED} if send_at else {}),
        )
        if not changed:
            raise CampaignError("This campaign was started already.")
        if not send_at:
            engine.begin(company, campaign.pk)


def _move(campaign, before, after, message):
    if not Campaign.objects.filter(pk=campaign.pk, status__in=before).update(
        status=after, note="", updated_at=timezone.now()
    ):
        raise CampaignError(message)


def unschedule(campaign):
    _move(campaign, [State.SCHEDULED], State.DRAFT, "It has started already.")


def pause(campaign):
    _move(campaign, [State.PREPARING, State.SENDING], State.PAUSED, "It is not sending just now.")


def resume(company, campaign):
    if campaign.sender is None:
        raise CampaignError("The From address was removed. Copy the campaign to use another.")
    try:
        check_sender(company, campaign.sender)
    except CannotSend as error:
        raise CampaignError(str(error)) from None
    # Without a start time the list of people was not finished yet.
    after = State.SENDING if campaign.started_at else State.PREPARING
    Campaign.objects.filter(pk=campaign.pk).update(trouble=0)
    _move(campaign, [State.PAUSED], after, "It is not paused.")
    if campaign.started_at:
        engine.start_lanes(campaign)
    else:
        transaction.on_commit(lambda: engine.prepare.delay(company.pk, campaign.pk))


@transaction.atomic
def stop(company, campaign):
    """For good. Those who have it, have it; nobody else gets it."""
    Company.objects.select_for_update().get(pk=company.pk)
    before = [State.PREPARING, State.SENDING, State.PAUSED]
    _move(campaign, before, State.STOPPED, "It has finished already.")
    Campaign.objects.filter(pk=campaign.pk).update(
        finished_at=timezone.now(), total=campaign.recipients.count()
    )
    engine.skip_waiting(campaign)


def copy(campaign, by):
    return Campaign.objects.create(
        name=f"{campaign.name[:92]} (copy)",
        email=campaign.email,
        sender=campaign.sender,
        everyone=campaign.everyone,
        audience=campaign.audience,
        per_hour=campaign.per_hour,
        track=campaign.track,
        subject_b=campaign.subject_b,
        email_b=campaign.email_b,
        test_percent=campaign.test_percent,
        test_by=campaign.test_by,
        test_hours=campaign.test_hours,
        by=by,
    )


def counts(campaign):
    """How many people are in each state, and how far along it is."""
    found = Counter(
        dict(campaign.recipients.order_by().values_list("status").annotate(n=Count("pk")))
    )
    waiting = sum(found[status] for status in Recipient.OPEN)
    finished = sum(found.values()) - waiting
    total = campaign.total or sum(found.values())
    return {
        **{status.value: found[status] for status in Recipient.Status},
        "left": waiting,
        "finished": finished,
        "total": total,
        "percent": 100 * finished // total if total else 0,
    }


AFTERWARDS = ("opened", "clicked", "bounced", "complained", "unsubscribed")


def test_result(campaign):
    """Both versions of an A/B test, side by side."""
    found = engine.shares(campaign)
    return [
        {
            "name": variant.upper(),
            "subject": campaign.subject_b if variant == "b" else campaign.subject,
            "won": campaign.winner == variant,
            "percent": f"{100 * numbers['share']:.1f}%",
            **numbers,
        }
        for variant, numbers in found.items()
    ]


def report(campaign):
    """What people did with it. Shares are of the emails that did not come back."""
    found = campaign.recipients.aggregate(
        sent=Count("pk", filter=Q(status=Recipient.Status.SENT)),
        arrived=Count("pk", filter=Q(status=Recipient.Status.SENT, bounced_at=None)),
        **{name: Count("pk", filter=Q(**{f"{name}_at__isnull": False})) for name in AFTERWARDS},
    )
    for name in AFTERWARDS:
        # Refused at the door never counted as sent, but it did bounce.
        base = found["arrived"] + found["bounced"] if name == "bounced" else found["arrived"]
        found[f"{name}_share"] = f"{100 * found[name] / base:.1f}%" if base else "0%"
    people = dict(
        Event.objects.filter(campaign=campaign, kind=Event.Kind.CLICK, is_machine=False)
        .order_by()
        .values_list("link")
        .annotate(n=Count("pk"))
    )
    links = [
        {"url": url, "people": people.get(number, 0)}
        for number, url in enumerate(campaign.links, 1)
    ]
    found["links"] = sorted(links, key=lambda link: -link["people"])
    return found
