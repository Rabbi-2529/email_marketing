from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from apps.contacts.models import Contact
from apps.core.models import CompanyOwnedModel
from apps.sending.models import Sender
from apps.templates_lib.models import EmailTemplate


class Campaign(CompanyOwnedModel):
    """One email to many people.

    What is sent is copied from the design when the campaign is approved, so a later change
    to the design cannot slip into emails nobody approved.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SCHEDULED = "scheduled", "Scheduled"
        PREPARING = "preparing", "Getting ready"
        SENDING = "sending", "Sending"
        PAUSED = "paused", "Paused"
        SENT = "sent", "Sent"
        STOPPED = "stopped", "Stopped"

    TONES = {
        Status.DRAFT: "plain",
        Status.SCHEDULED: "info",
        Status.PREPARING: "info",
        Status.SENDING: "info",
        Status.PAUSED: "warn",
        Status.SENT: "ok",
        Status.STOPPED: "bad",
    }

    name = models.CharField(max_length=100)
    email = models.ForeignKey(
        EmailTemplate, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="Design"
    )
    sender = models.ForeignKey(
        Sender, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="From"
    )
    everyone = models.BooleanField(default=False)
    audience = models.JSONField(default=dict)  # ids: see audience.GROUPS
    per_hour = models.PositiveIntegerField(
        "Emails per hour",
        null=True,
        blank=True,
        validators=[MinValueValidator(10)],
        help_text="Send slowly, so replies and orders do not all come at once. "
        "Empty means as fast as allowed.",
    )

    subject = models.CharField(max_length=200, blank=True)
    preheader = models.CharField(max_length=200, blank=True)
    design = models.JSONField(default=dict)

    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    send_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    cursor = models.BigIntegerField(default=0)  # the last contact put on the list
    total = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=300, blank=True)  # why it is paused or waiting
    trouble = models.PositiveSmallIntegerField(default=0)  # failed tries in a row
    next_at = models.DateTimeField(null=True)  # with `per_hour`: when it may send again
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-pk"]
        indexes = [models.Index(fields=["status", "send_at"])]

    def __str__(self):
        return self.name

    @property
    def tone(self):
        return self.TONES[self.status]

    @property
    def is_busy(self):
        return self.status in (self.Status.PREPARING, self.Status.SENDING)


class Recipient(CompanyOwnedModel):
    """One person in one campaign. The row is what stops a second copy: it moves from
    waiting to queued to sending to a result, and never back once an email may have left."""

    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        QUEUED = "queued", "Next in line"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"
        UNSURE = "unsure", "Not sure"

    OPEN = (Status.WAITING, Status.QUEUED, Status.SENDING)
    TONES = {Status.SENT: "ok", Status.FAILED: "bad", Status.UNSURE: "warn"}

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="recipients")
    contact = models.ForeignKey(Contact, on_delete=models.SET_NULL, null=True, related_name="+")
    email = models.EmailField()
    status = models.CharField(max_length=10, choices=Status, default=Status.WAITING)
    lane = models.PositiveSmallIntegerField(null=True)  # which worker holds it
    tries = models.PositiveSmallIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    sent_at = models.DateTimeField(null=True)
    provider_id = models.CharField(max_length=200, blank=True)
    error = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "email"], name="once_per_campaign")
        ]
        indexes = [models.Index(fields=["campaign", "status", "id"])]

    def __str__(self):
        return f"{self.email} in {self.campaign_id}"

    @property
    def tone(self):
        return self.TONES.get(self.status, "plain")


class Lane(CompanyOwnedModel):
    """A campaign is sent by a few workers side by side, each in its own lane.

    The token says which job holds the lane. If the lane is not renewed in time, its worker
    is gone, and a new token hands the lane to another.
    """

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="lanes")
    number = models.PositiveSmallIntegerField()
    token = models.CharField(max_length=32)
    busy_until = models.DateTimeField(null=True)  # None: nobody is in it

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "number"], name="one_lane_each")]

    def __str__(self):
        return f"{self.campaign_id}, lane {self.number}"
