"""Saving what happened, and posting it.

A company's server may get the same event twice (it answered, but we never saw the answer), so
each has an id. It never misses one, unless it stays down for three days.
"""

import hashlib
import hmac
import json
import time
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.jobs import company_job

from .models import Call, Notice, Webhook, notice_id
from .post import post

AT_ONCE = 100  # events in one request
ROUNDS = 20  # requests in one job, so others get their turn
LEASE = timedelta(minutes=2)
FIRST_WAIT, LONGEST_WAIT = timedelta(seconds=30), timedelta(hours=6)
GIVE_UP = timedelta(days=3)


def listeners(kind):
    return [hook for hook in Webhook.objects.filter(is_active=True) if kind in hook.events]


def notify(kind, data, hooks=None):
    """Tell everyone who asked about this. Call where the thing itself is saved. `hooks` saves
    looking them up again."""
    hooks = listeners(kind) if hooks is None else hooks
    if not hooks:
        return
    uid = notice_id()  # the same thing has the same id everywhere
    Notice.objects.bulk_create(Notice(webhook=h, kind=kind, data=data, uid=uid) for h in hooks)
    for hook in hooks:
        wake(hook)


def wake(hook):
    if Webhook.objects.filter(pk=hook.pk, woken=False).update(woken=True):
        transaction.on_commit(lambda: deliver.delay(hook.company_id, hook.pk))


def signature(secret, moment, body):
    """What a receiver works out for itself to know the request is ours."""
    mac = hmac.new(secret.encode(), f"{moment}.".encode() + body, hashlib.sha256)
    return f"t={moment},v1={mac.hexdigest()}"


def _post(hook, events):
    body = json.dumps({"events": events}, ensure_ascii=False).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "EmailMarketing-Webhook/1",
        "Webhook-Signature": signature(hook.secret, int(time.time()), body),
    }
    status, error, ms = post(hook.url, body, headers)
    return Call.objects.create(webhook=hook, events=len(events), status=status, error=error, ms=ms)


def event(notice):
    return {
        "id": notice.uid,
        "type": notice.kind,
        "created_at": notice.created_at.isoformat(timespec="seconds"),
        "data": notice.data,
    }


def send_test(hook):
    """Now, whatever its state. Returns the Call."""
    data = {"email": "nadia@example.com", "message": None, "campaign": None}
    sample = Notice(webhook=hook, kind="test", data=data, created_at=timezone.now())
    return _post(hook, [event(sample)])


@company_job
def deliver(company, pk):
    """Post what waits, oldest first. Only one job at a time does this for a webhook."""
    Webhook.objects.filter(pk=pk).update(woken=False)
    for _ in range(ROUNDS):
        now = timezone.now()
        free = Q(busy_until=None) | Q(busy_until__lte=now)
        due = Q(next_at=None) | Q(next_at__lte=now)
        mine = Webhook.objects.filter(free, due, pk=pk, is_active=True)
        if not mine.update(busy_until=now + LEASE):
            return
        hook = Webhook.objects.get(pk=pk)
        waiting = hook.notices.filter(sent_at=None).order_by("pk")
        try:
            rows = list(waiting[:AT_ONCE])
            if rows and not _told(hook, rows):
                return
        finally:
            Webhook.objects.filter(pk=pk).update(busy_until=None)
        # Looked at again after letting go: another job may have left because we were busy.
        if not rows and not waiting.exists():
            return
    wake(hook)


def _told(hook, rows):
    call = _post(hook, [event(row) for row in rows])
    now = timezone.now()
    if call.is_ok:
        Notice.objects.filter(pk__in=[row.pk for row in rows]).update(sent_at=now)
        if hook.fails:
            Webhook.objects.filter(pk=hook.pk).update(
                fails=0, failing_since=None, next_at=None, problem=""
            )
        return True
    since = hook.failing_since or now
    values = {
        "fails": min(hook.fails + 1, 100),
        "failing_since": since,
        "problem": call.error[:300],
        "next_at": now + min(FIRST_WAIT * 2 ** min(hook.fails, 12), LONGEST_WAIT),
    }
    if now - since > GIVE_UP:
        values |= {"is_active": False, "problem": f"Switched off after three days. {call.error}"}
    Webhook.objects.filter(pk=hook.pk).update(**values)
    return False


@company_job
def resume(company):
    """Every minute: retries that are due, and work a restart left behind."""
    for pk in (
        Webhook.objects.filter(is_active=True, notices__sent_at=None, notices__isnull=False)
        .values_list("pk", flat=True)
        .distinct()
    ):
        deliver.delay(company.pk, pk)


@company_job
def clean_up(company):
    old = timezone.now() - timedelta(days=14)
    Notice.objects.filter(created_at__lt=old).delete()
    Call.objects.filter(created_at__lt=old).delete()
