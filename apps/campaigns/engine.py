"""Sending a campaign.

Rules that keep anyone from getting an email twice, even if the server dies at any moment:

1. Each person is one row, once per campaign. The database enforces it.
2. A worker first takes a batch (waiting -> queued). Queued emails have not left, so if the
   worker dies they go back to waiting.
3. Just before each email is handed over its row is saved as `sending`, and only the worker
   whose change went through sends it.
4. A row still `sending` after its worker died may or may not have left. It becomes
   `unsure` and is not sent again.
"""

import logging
import secrets
import time as clock
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from email.errors import MessageError

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.billing.access import forget_access
from apps.billing.usage import room
from apps.companies.models import Company
from apps.contacts.models import Contact, Segment, Suppression
from apps.contacts.segments import RuleError, people
from apps.contacts.services import active_fields
from apps.core.jobs import company_job
from apps.sending.mail import (
    CannotSend,
    Email,
    check_sender,
    count_emails,
    give_back,
    raw_for,
    return_path,
)
from apps.sending.models import Sender, SendingServer
from apps.sending.providers import SendError, connect
from apps.sending.warmup import count_today, give_back_today, left_today
from apps.templates_lib.services import Draft
from apps.webhooks.outbox import listeners, notify

from .audience import AudienceError, audience_of
from .events import about, check_health, is_gone, record_bounce
from .links import add_tracking, code_for, unsubscribe_headers, unsubscribe_url
from .models import Campaign, Lane, Recipient

logger = logging.getLogger(__name__)

LIST_BATCH = 2000
BATCH = 100
LEASE = timedelta(minutes=3)
CHECK_EVERY = 2  # seconds between looking whether someone paused the campaign
RETRY_AFTER = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))
MAX_TROUBLE = 12
Status, State = Recipient.Status, Campaign.Status


# --- 1. Writing the list of people ------------------------------------------


@company_job
def prepare(company, campaign_id):
    """Put everyone on the list, in batches. Safe to run twice, or side by side."""
    campaign = Campaign.objects.filter(pk=campaign_id, status=State.PREPARING).first()
    if campaign is None:
        return
    try:
        # Someone who typed the addresses has made the list already.
        audience = Contact.objects.none() if campaign.is_direct else audience_of(campaign)
        while _list_batch(campaign, audience):
            pass
    except AudienceError as error:
        pause(campaign, str(error))
        return
    start_lanes(campaign)


@transaction.atomic
def _list_batch(campaign, audience):
    fresh = Campaign.objects.select_for_update().get(pk=campaign.pk)
    if fresh.status != State.PREPARING:
        return False
    rows = list(
        audience.filter(pk__gt=fresh.cursor).order_by("pk").values_list("pk", "email")[:LIST_BATCH]
    )
    if rows:
        Recipient.objects.bulk_create(
            [Recipient(campaign=fresh, contact_id=pk, email=email) for pk, email in rows],
            ignore_conflicts=True,
        )
        Campaign.objects.filter(pk=fresh.pk).update(cursor=rows[-1][0], updated_at=timezone.now())
        return True
    Campaign.objects.filter(pk=fresh.pk).update(
        status=State.SENDING, total=fresh.recipients.count(), started_at=timezone.now(),
        test_until=split_test(fresh),
    )  # fmt: skip
    return False


def add_people(campaign, rows):
    """More people for one step of an automation. Call inside a transaction."""
    fresh = Campaign.objects.select_for_update().get(pk=campaign.pk)
    before = fresh.recipients.count()
    Recipient.objects.bulk_create(rows, ignore_conflicts=True)
    after = fresh.recipients.count()
    if after == before:
        return
    changes = {"total": after, "updated_at": timezone.now()}
    if fresh.status == State.SENT:
        changes["status"] = State.SENDING
    Campaign.objects.filter(pk=fresh.pk).update(**changes)
    transaction.on_commit(lambda: start_lanes(fresh))


# --- A/B tests: some people get version A or B first, the rest get the better one


def split_test(campaign):
    """Pick at random who gets A and who gets B. Returns when the winner is chosen."""
    if not campaign.test_percent:
        return None
    people = campaign.recipients.filter(status=Status.WAITING)
    total = people.count()
    size = min(max(total * campaign.test_percent // 100, 2), total)
    chosen = list(people.order_by("?").values_list("pk", flat=True)[:size])
    for number, variant in enumerate("ab"):
        mine = chosen[number::2]
        for start in range(0, len(mine), 900):
            campaign.recipients.filter(pk__in=mine[start : start + 900]).update(variant=variant)
    return timezone.now() + timedelta(hours=campaign.test_hours) if size < total else None


def shares(campaign):
    """What each version did: {"a": {"sent", "did", "share"}, "b": ...}."""
    found = {}
    for variant in "ab":
        numbers = campaign.recipients.filter(
            variant=variant, status=Status.SENT, bounced_at=None
        ).aggregate(sent=Count("pk"), did=Count(f"{campaign.test_by}_at"))
        numbers["share"] = numbers["did"] / numbers["sent"] if numbers["sent"] else 0
        found[variant] = numbers
    return found


def _choose_winner(campaign):
    """With equal results the first version wins."""
    found = shares(campaign)
    winner = "b" if found["b"]["share"] > found["a"]["share"] else "a"
    campaign.recipients.filter(variant="", status=Status.WAITING).update(variant=winner)
    Campaign.objects.filter(pk=campaign.pk).update(winner=winner, note="")


# --- 2. Lanes ---------------------------------------------------------------


def start_lanes(campaign):
    """Give every lane that nobody is in to a new worker."""
    campaign.refresh_from_db()
    if campaign.status != State.SENDING:
        return
    # A slow campaign needs one lane; more would only wait for each other.
    wanted = 1 if campaign.per_hour else settings.CAMPAIGN_LANES
    now = timezone.now()
    for number in range(min(wanted, campaign.total // BATCH + 1)):
        token = secrets.token_hex(16)
        with transaction.atomic():
            lane, is_new = Lane.objects.select_for_update().get_or_create(
                campaign=campaign,
                number=number,
                defaults={"token": token, "busy_until": now + LEASE},
            )
            if not is_new:
                if lane.busy_until and lane.busy_until > now:
                    continue
                Lane.objects.filter(pk=lane.pk).update(token=token, busy_until=now + LEASE)
        hand_over(campaign.company_id, campaign.pk, number, token, 0)


def hand_over(company_id, campaign_id, number, token, wait):
    """Queue the next batch of a lane, after `wait` seconds."""
    run_lane.apply_async((company_id, campaign_id, number, token), countdown=wait or None)


def _next(lane, wait=0):
    """The same lane goes on, under a new token, so an old job that turns up late does
    nothing."""
    token = secrets.token_hex(16)
    until = timezone.now() + timedelta(seconds=wait) + LEASE
    if Lane.objects.filter(pk=lane.pk, token=lane.token).update(token=token, busy_until=until):
        hand_over(lane.company_id, lane.campaign_id, lane.number, token, wait)


def _leave(lane):
    Lane.objects.filter(pk=lane.pk, token=lane.token).update(busy_until=None)


@company_job
def run_lane(company, campaign_id, number, token):
    lane = Lane.objects.filter(campaign_id=campaign_id, number=number, token=token).first()
    if lane is None:
        return
    batch = _claim(company, lane)
    if isinstance(batch, Batch):
        wait = _send(company, lane, batch)
        _return_unsent(lane)
        _next(lane, wait)
    elif batch is None:
        _leave(lane)
    else:
        _next(lane, batch)


# --- 3. Taking a batch ------------------------------------------------------


@dataclass
class Batch:
    campaign: Campaign
    sender: Sender
    rows: list


@transaction.atomic
def _claim(company, lane):
    """A batch to send, a number of seconds to wait, or None when this lane is done."""
    # The company first, as everywhere, so nothing can deadlock.
    Company.objects.select_for_update().get(pk=company.pk)
    company.refresh_from_db()
    forget_access(company)
    campaign = Campaign.objects.select_for_update().get(pk=lane.campaign_id)
    release(campaign, lane.number)
    if campaign.status != State.SENDING:
        return None
    now = timezone.now()

    sender = (
        Sender.objects.select_related("domain").filter(pk=campaign.sender_id).first()
        if campaign.sender_id
        else None
    )
    if sender is None:
        return pause(campaign, "The From address was removed. Copy the campaign to use another.")
    # Read again under lock: every company on this server shares its pace.
    server = SendingServer.objects.select_for_update().get(pk=sender.domain.server_id)
    sender.domain.server = server
    try:
        check_sender(company, sender)
    except CannotSend as error:
        return pause(campaign, str(error))

    size = BATCH
    for paced in (campaign, server):
        if paced.per_hour:
            if paced.next_at and paced.next_at > now:
                return _seconds(paced.next_at - now)
            size = min(size, max(paced.per_hour // 60, 1))
    today = left_today(sender.domain)
    if today == 0:
        _note(campaign, "This domain is new, so it sends a little more each day. It goes on "
                        "tomorrow by itself.")  # fmt: skip
        tomorrow = datetime.combine(timezone.localdate() + timedelta(days=1), time.min)
        return _seconds(timezone.make_aware(tomorrow) - now)
    allowed = room(company, "emails")
    if allowed == 0:
        return pause(campaign, "You used all emails of this month. Resume next month, or ask for "
                               "a bigger package.")  # fmt: skip
    size = min(n for n in (size, today, allowed) if n is not None)

    held = None  # until when most people wait for the result of an A/B test
    if campaign.test_until and not campaign.winner:
        if campaign.test_until <= now:
            _choose_winner(campaign)
        else:
            held = campaign.test_until
    waiting = campaign.recipients.filter(status=Status.WAITING)
    if held:
        waiting = waiting.exclude(variant="")
    ready = waiting.filter(Q(retry_at=None) | Q(retry_at__lte=now)).order_by("pk")
    rows = list(ready.select_related("contact")[:size])
    if not rows:
        later = waiting.order_by("retry_at").values_list("retry_at", flat=True).first()
        if later:
            _note(campaign, "Almost done. Some inboxes asked us to try again later.")
            return _seconds(later - now)
        if held:
            at = timezone.localtime(held)
            _note(campaign, f"The test is running. The better version goes out at {at:%H:%M}, "
                            f"{at:%d %b}.")  # fmt: skip
            return _seconds(held - now)
        if campaign.recipients.filter(status__in=Recipient.OPEN).exists():
            return 10  # other lanes are finishing
        Campaign.objects.filter(pk=campaign.pk).update(status=State.SENT, finished_at=now, note="")
        return None

    number = len(rows)
    count_emails(company, number)
    count_today(sender.domain, number)
    Recipient.objects.filter(pk__in=[r.pk for r in rows]).update(
        status=Status.QUEUED, lane=lane.number
    )
    for paced in (campaign, server):
        if paced.per_hour:
            gap = timedelta(hours=number / paced.per_hour)
            type(paced).objects.filter(pk=paced.pk).update(next_at=now + gap)
    if not campaign.trouble:
        _note(campaign, "")
    return Batch(campaign, sender, rows)


def _seconds(gap):
    """Not too long, so pausing or a changed limit is noticed soon."""
    return min(max(int(gap.total_seconds()) + 1, 1), 300)


def _note(campaign, text):
    if campaign.note != text:
        Campaign.objects.filter(pk=campaign.pk).update(note=text)


def pause(campaign, reason):
    Campaign.objects.filter(pk=campaign.pk, status__in=(State.PREPARING, State.SENDING)).update(
        status=State.PAUSED, note=reason
    )


def release(campaign, number):
    """Give back what a lane still held. Call with the company locked."""
    held = campaign.recipients.filter(lane=number)
    held.filter(status=Status.SENDING).update(
        status=Status.UNSURE,
        lane=None,
        error="The server stopped at this moment. Not sent again, to avoid a second copy.",
    )
    back = held.filter(status=Status.QUEUED).update(status=Status.WAITING, lane=None)
    _uncount(campaign, back)
    if campaign.status == State.STOPPED:
        skip_waiting(campaign)


def skip_waiting(campaign):
    campaign.recipients.filter(status=Status.WAITING).update(
        status=Status.SKIPPED, error="The campaign was stopped."
    )


def _uncount(campaign, number):
    if number:
        give_back(number)
        domain = Sender.objects.filter(pk=campaign.sender_id).values_list("domain_id", flat=True)
        if domain_id := domain.first():
            give_back_today(domain_id, number)


@transaction.atomic
def _return_unsent(lane):
    Company.objects.select_for_update().get(pk=lane.company_id)
    if Lane.objects.filter(pk=lane.pk, token=lane.token).exists():
        release(Campaign.objects.get(pk=lane.campaign_id), lane.number)


# --- 4. Sending it ----------------------------------------------------------


def version(company, campaign, variant="a"):
    """The approved email. Version B may differ in its subject, its design, or both."""
    subject, preheader, design = campaign.subject, campaign.preheader, campaign.design
    if variant == "b":
        subject = campaign.subject_b or subject
        if campaign.design_b:
            preheader, design = campaign.preheader_b, campaign.design_b
    return Draft(company, design, subject, preheader, campaign.columns)


class Writer:
    """Makes each person's email. The design is drawn once per batch."""

    def __init__(self, company, batch):
        campaign = batch.campaign
        self.company, self.sender = company, batch.sender
        self.versions = {}
        for variant in {row.variant or "a" for row in batch.rows}:
            compiled = version(company, campaign, variant).compile()
            if campaign.track:
                add_tracking(compiled, campaign.links)
            self.versions[variant] = compiled
        self.fields = list(active_fields())
        contacts = [r.contact_id for r in batch.rows if r.contact_id]
        self.segments = {
            part[0]: self._members(part[0], contacts)
            for compiled in self.versions.values()
            for part in compiled.parts
            if part[0] is not None
        }

    @staticmethod
    def _members(segment_id, contacts):
        segment = Segment.objects.filter(pk=segment_id).first()
        try:
            found = people(segment.rules, segment.match_all) if segment else Contact.objects.none()
            return set(found.filter(pk__in=contacts).values_list("pk", flat=True))
        except RuleError:
            return set()

    def raw(self, row):
        code = code_for(row)
        values = row.details(self.company, self.fields, unsubscribe_url(code))
        values["_code"] = code
        mine = {pk for pk, members in self.segments.items() if row.contact_id in members}
        subject, html, text = self.versions[row.variant or "a"].fill(values, mine)
        email = Email(row.email, subject, text, html, unsubscribe_headers(code), ref=code)
        return raw_for(email, self.sender)


def _send(company, lane, batch):
    """Send the batch. Returns how many seconds to wait before the next one."""
    campaign, sender = batch.campaign, batch.sender
    blocked = set(
        Suppression.objects.filter(email__in=[r.email for r in batch.rows]).values_list(
            "email", flat=True
        )
    )
    done, unsent, checked = None, 0, clock.monotonic()
    hooks = listeners("delivered")
    try:
        writer = Writer(company, batch)
        with connect(sender.domain.server) as send:
            for row in batch.rows:
                if clock.monotonic() - checked > CHECK_EVERY:
                    checked = clock.monotonic()
                    if not _still_ours(lane):
                        break
                refusal = (
                    "The contact was deleted."
                    if row.contact is None and (row.values is None or campaign.is_auto)
                    else "On your blocked list." if row.email in blocked
                    else ""
                )  # fmt: skip
                if refusal:
                    unsent += _record(row, Status.SKIPPED, error=refusal, before=Status.QUEUED)
                    continue
                try:
                    raw = writer.raw(row)
                except (MessageError, ValueError, UnicodeError) as error:
                    logger.warning("Recipient %s: %s", row.pk, error)
                    text = "This address cannot be used in an email."
                    unsent += _record(row, Status.FAILED, error=text, before=Status.QUEUED)
                    continue
                # One save for both, which halves the work: the last one left, this one leaves.
                with transaction.atomic():
                    if done:
                        _sent(done, hooks)
                        done = None
                    if not _record(row, Status.SENDING, before=Status.QUEUED):
                        continue  # another worker has it
                try:
                    provider_id = send(raw, sender.email, row.email, return_path(sender.domain))
                    done = (row, Status.SENT, "", provider_id)
                except SendError as error:
                    if error.kind in ("busy", "server"):
                        _record(row, Status.QUEUED)
                        raise
                    unsent += _refused(row, error)
    except SendError as error:
        return _stumble(campaign, error)
    except Exception:
        logger.exception("Campaign %s, lane %s", campaign.pk, lane.number)
        return _stumble(campaign, SendError("busy", "Something went wrong on our side."))
    finally:
        if done:
            with transaction.atomic():
                _sent(done, hooks)
        if unsent:
            _uncount(campaign, unsent)
            check_health(campaign.pk)
    if campaign.trouble:
        Campaign.objects.filter(pk=campaign.pk).update(trouble=0, note="")
    return 0


def _record(row, status, error="", provider_id="", before=None):
    """Save a result. Returns 1 if the row was still ours to change."""
    states = (before,) if before else (Status.SENDING, Status.UNSURE)
    values = {"status": status, "error": error[:300]}
    if status == Status.SENT:
        values |= {"sent_at": timezone.now(), "provider_id": provider_id}
    if status not in (Status.QUEUED, Status.SENDING):
        values["lane"] = None
    rows = Recipient.objects.filter(pk=row.pk, status__in=states)
    if before:
        rows = rows.filter(lane__isnull=False)
    return rows.update(**values)


def _sent(done, hooks):
    if _record(*done) and hooks:
        notify("delivered", about(done[0]), hooks)


def _refused(row, error):
    """This person did not get it. Returns how many emails to give back."""
    if error.kind == "unsure":
        _record(row, Status.UNSURE, error=str(error))
        return 0
    if error.kind == "later" and row.tries < len(RETRY_AFTER):
        Recipient.objects.filter(pk=row.pk, status=Status.SENDING).update(
            status=Status.WAITING,
            lane=None,
            tries=F("tries") + 1,
            retry_at=timezone.now() + RETRY_AFTER[row.tries],
            error=str(error),
        )
        return 1
    _record(row, Status.FAILED, error=str(error))
    if error.kind == "address" and is_gone(str(error)):
        record_bounce(row, str(error), gone=True)
    return 1


def _stumble(campaign, error):
    """Nobody gets through. Wait a little longer each time, and stop after a while."""
    if error.kind == "server" or campaign.trouble + 1 >= MAX_TROUBLE:
        pause(campaign, f"{error} Fix this, then resume.")
        return 0
    Campaign.objects.filter(pk=campaign.pk).update(
        trouble=F("trouble") + 1, note=f"Trying again soon. {error}"[:300]
    )
    return min(60 * (campaign.trouble + 1), 600)


def _still_ours(lane):
    """Renew the lane. False if someone paused the campaign or another worker took over."""
    ours = Lane.objects.filter(pk=lane.pk, token=lane.token)
    if not ours.update(busy_until=timezone.now() + LEASE):
        return False
    return Campaign.objects.filter(pk=lane.campaign_id, status=State.SENDING).exists()


# --- 5. The timer -----------------------------------------------------------


@company_job
def advance(company):
    """Every minute, for companies with something going on."""
    now = timezone.now()
    due = Campaign.objects.filter(status=State.SCHEDULED, send_at__lte=now)
    for pk in due.values_list("pk", flat=True):
        begin(company, pk)
    # A list that has not grown for a while lost its worker.
    for campaign in Campaign.objects.filter(status=State.PREPARING, updated_at__lte=now - LEASE):
        prepare.delay(company.pk, campaign.pk)
    for campaign in Campaign.objects.filter(status=State.SENDING):
        start_lanes(campaign)
    left = Lane.objects.filter(busy_until__lte=now).exclude(campaign__status=State.SENDING)
    for lane in left.select_related("campaign"):
        with transaction.atomic():
            Company.objects.select_for_update().get(pk=company.pk)
            release(lane.campaign, lane.number)
            _leave(lane)


def begin(company, pk):
    """Start now. Only one caller can win, however many try."""
    states = (State.DRAFT, State.SCHEDULED)
    changed = Campaign.objects.filter(pk=pk, status__in=states).update(
        status=State.PREPARING, note="", updated_at=timezone.now()
    )
    if changed:
        transaction.on_commit(lambda: prepare.delay(company.pk, pk))
        return True
    return False
