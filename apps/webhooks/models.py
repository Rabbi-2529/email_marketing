"""Telling a company's own systems what happened to its emails.

What happened is first saved as a Notice, in the same transaction as the thing itself, so
nothing is lost when their server or ours is down.
"""

import secrets

from django.db import models

from apps.core.fields import EncryptedTextField
from apps.core.models import CompanyOwnedModel


def new_secret():
    return f"whsec_{secrets.token_urlsafe(32)}"


def notice_id():
    return f"evt_{secrets.token_hex(12)}"


class Webhook(CompanyOwnedModel):
    class Kind(models.TextChoices):
        DELIVERED = "delivered", "Delivered"
        OPENED = "opened", "Opened"
        CLICKED = "clicked", "Clicked"
        BOUNCED = "bounced", "Bounced"
        COMPLAINED = "complained", "Marked as spam"
        UNSUBSCRIBED = "unsubscribed", "Unsubscribed"
        FAILED = "failed", "Could not be sent"

    url = models.CharField("Address", max_length=500)
    secret = EncryptedTextField(default=new_secret)
    events = models.JSONField(default=list)
    is_active = models.BooleanField("On", default=True)

    woken = models.BooleanField(default=False)  # a job for it is on its way
    busy_until = models.DateTimeField(null=True)  # a job is posting to it now
    next_at = models.DateTimeField(null=True)  # after a failure: not before this
    fails = models.PositiveSmallIntegerField(default=0)  # in a row
    failing_since = models.DateTimeField(null=True)
    problem = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return self.url

    @property
    def state(self):
        """(label, tone) for a badge."""
        if not self.is_active:
            return ("Off", "bad" if self.problem else "plain")
        return ("Failing, trying again", "warn") if self.failing_since else ("Working", "ok")


class Notice(CompanyOwnedModel):
    """One thing that happened, waiting to be told or told."""

    webhook = models.ForeignKey(Webhook, on_delete=models.CASCADE, related_name="notices")
    uid = models.CharField(max_length=32, default=notice_id)
    kind = models.CharField(max_length=15)
    data = models.JSONField(default=dict)
    sent_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["webhook", "sent_at", "id"])]

    def __str__(self):
        return f"{self.kind} {self.uid}"


class Call(CompanyOwnedModel):
    """One request we made, kept for a while to help find mistakes."""

    webhook = models.ForeignKey(Webhook, on_delete=models.CASCADE, related_name="calls")
    events = models.PositiveSmallIntegerField()
    status = models.PositiveSmallIntegerField(null=True)  # None: no answer at all
    error = models.CharField(max_length=300, blank=True)
    ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return f"{self.webhook_id}: {self.status or self.error}"

    @property
    def is_ok(self):
        return self.status is not None and 200 <= self.status < 300
