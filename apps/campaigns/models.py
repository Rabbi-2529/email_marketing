from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from apps.contacts.models import Contact
from apps.core.models import CompanyOwnedModel
from apps.sending.models import Sender
from apps.templates_lib.details import values_for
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
        EmailTemplate,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        verbose_name="Template",
    )
    sender = models.ForeignKey(
        Sender, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="From"
    )
    # Made on the Send Email page from typed addresses or a file: its people are on the list of
    # recipients from the start, and need not be contacts.
    is_direct = models.BooleanField(default=False)
    columns = models.JSONField(default=list)  # details from that file, as {{key}}
    # The emails of one step of an automation. People are added to it as they get there, so it
    # goes between "sent" and "sending" for as long as the automation lives.
    is_auto = models.BooleanField(default=False)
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

    track = models.BooleanField(
        "Count opens and clicks",
        default=True,
        help_text="Links pass through this site first, and a tiny invisible picture shows opens.",
    )
    links = models.JSONField(default=list)  # where each counted link goes, fixed at approval

    subject = models.CharField(max_length=200, blank=True)
    preheader = models.CharField(max_length=200, blank=True)
    design = models.JSONField(default=dict)

    # An A/B test: a part of the people gets version A or B, and the better one goes to the rest.
    subject_b = models.CharField("Second subject", max_length=200, blank=True)
    email_b = models.ForeignKey(
        EmailTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name="Second template",
    )  # fmt: skip
    design_b = models.JSONField(default=dict)
    preheader_b = models.CharField(max_length=200, blank=True)
    test_percent = models.PositiveSmallIntegerField(null=True)  # None: no test
    test_by = models.CharField(max_length=10, default="opened")  # or clicked
    test_hours = models.PositiveSmallIntegerField(default=4)
    test_until = models.DateTimeField(null=True)
    winner = models.CharField(max_length=1, blank=True)  # a or b

    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    send_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    cursor = models.BigIntegerField(default=0)  # the last contact put on the list
    total = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=300, blank=True)  # why it is paused or waiting
    trouble = models.PositiveSmallIntegerField(default=0)  # failed tries in a row
    was_stopped_for_harm = models.BooleanField(default=False)  # see events.check_health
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
    values = models.JSONField(null=True)  # details of someone who need not be a contact
    turn = models.PositiveBigIntegerField(default=0)  # an automation may email someone again
    variant = models.CharField(max_length=1, blank=True)  # a or b; empty: waits for the winner
    status = models.CharField(max_length=10, choices=Status, default=Status.WAITING)
    lane = models.PositiveSmallIntegerField(null=True)  # which worker holds it
    tries = models.PositiveSmallIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    sent_at = models.DateTimeField(null=True)
    provider_id = models.CharField(max_length=200, blank=True)
    error = models.CharField(max_length=300, blank=True)

    # What happened afterwards: the first time, and how often. Only people count, not machines.
    opened_at = models.DateTimeField(null=True)
    clicked_at = models.DateTimeField(null=True)
    bounced_at = models.DateTimeField(null=True)
    complained_at = models.DateTimeField(null=True)
    unsubscribed_at = models.DateTimeField(null=True)
    opens = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "email", "turn"], name="once_per_campaign_turn"
            )
        ]
        indexes = [
            models.Index(fields=["campaign", "status", "id"]),
            models.Index(fields=["company", "sent_at"]),
            models.Index(fields=["company", "bounced_at"]),
        ]

    def __str__(self):
        return f"{self.email} in {self.campaign_id}"

    @property
    def tone(self):
        return self.TONES.get(self.status, "plain")

    def details(self, company, fields, unsubscribe_url=""):
        """What {{first_name}} and the others become. The file wins over the contact."""
        contact = self.contact or Contact(email=self.email)
        own = {key: value for key, value in (self.values or {}).items() if value}
        return values_for(contact, company, fields, unsubscribe_url) | own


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


class Event(CompanyOwnedModel):
    """The first time a person did something with an email. Repeats only raise the counters on
    the recipient, so opening an email a thousand times does not make a thousand rows."""

    class Kind(models.TextChoices):
        OPEN = "open", "Opened"
        CLICK = "click", "Clicked"
        UNSUBSCRIBE = "unsubscribe", "Unsubscribed"
        BOUNCE = "bounce", "Bounced"
        COMPLAINT = "complaint", "Marked as spam"

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="events")
    recipient = models.ForeignKey(Recipient, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=12, choices=Kind)
    link = models.PositiveSmallIntegerField(default=0)  # position in campaign.links, from 1
    is_machine = models.BooleanField(default=False)  # a virus scanner or preview, not a person
    detail = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "kind", "link", "is_machine"], name="first_time_only"
            )
        ]
        indexes = [
            models.Index(fields=["campaign", "kind", "created_at"]),
            models.Index(fields=["company", "kind", "created_at"]),
        ]

    def __str__(self):
        return f"{self.kind} by {self.recipient_id}"
