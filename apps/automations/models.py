from django.conf import settings
from django.db import models

from apps.campaigns.models import Campaign
from apps.contacts.models import Contact, ContactList, CustomField, Tag
from apps.core.models import CompanyOwnedModel
from apps.sending.models import Sender
from apps.templates_lib.models import EmailTemplate


class Automation(CompanyOwnedModel):
    """Steps that each person goes through by themselves, from the moment something happens."""

    class Trigger(models.TextChoices):
        LIST = "list", "Someone joins a group"
        CONTACT = "contact", "A new contact is added"
        TAG = "tag", "Someone gets a tag"
        DATE = "date", "A birthday or other yearly date"
        CART = "cart", "A shopping cart is left behind"
        EVENT = "event", "Your website or app reports something"

    name = models.CharField(max_length=80)
    trigger = models.CharField("It starts when", max_length=10, choices=Trigger)
    group = models.ForeignKey(
        ContactList, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    tag = models.ForeignKey(Tag, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    field = models.ForeignKey(
        CustomField, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        verbose_name="Date field",
    )  # fmt: skip
    days_before = models.PositiveSmallIntegerField("Days before the date", default=0)
    at_hour = models.PositiveSmallIntegerField("At", default=9)
    event = models.SlugField("Name of the event", max_length=40, blank=True)
    columns = models.JSONField(default=list)  # details that come with the event
    ends_on = models.SlugField(
        "Stop for a person when this event arrives", max_length=40, blank=True
    )
    with_imports = models.BooleanField("Also start for people from an imported file", default=False)
    sender = models.ForeignKey(
        Sender, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="Sender email"
    )
    is_on = models.BooleanField(default=False)
    on_since = models.DateTimeField(null=True)
    checked_at = models.DateTimeField(null=True)  # who came before this was looked at already
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return self.name


class Step(CompanyOwnedModel):
    class Kind(models.TextChoices):
        EMAIL = "email", "Send an email"
        WAIT = "wait", "Wait"
        ONLY = "only", "Go on only if"
        TAG = "tag", "Add a tag"

    class Test(models.TextChoices):
        OPENED = "opened", "they opened the last email"
        CLICKED = "clicked", "they clicked in the last email"
        NOT_OPENED = "not_opened", "they did not open the last email"
        NOT_CLICKED = "not_clicked", "they did not click in the last email"

    automation = models.ForeignKey(Automation, on_delete=models.CASCADE, related_name="steps")
    place = models.PositiveSmallIntegerField(default=0)
    kind = models.CharField(max_length=10, choices=Kind)
    minutes = models.PositiveIntegerField(default=0)
    test = models.CharField(max_length=12, choices=Test, blank=True)
    tag = models.ForeignKey(Tag, on_delete=models.SET_NULL, null=True, related_name="+")
    # The email belongs to this step alone. The campaign holds the version that goes out.
    email = models.OneToOneField(
        EmailTemplate, on_delete=models.SET_NULL, null=True, related_name="step"
    )
    campaign = models.OneToOneField(
        Campaign, on_delete=models.SET_NULL, null=True, related_name="step"
    )
    published = models.PositiveIntegerField(default=0)  # the revision of the email that goes out

    class Meta:
        ordering = ["place", "pk"]

    def __str__(self):
        return f"{self.get_kind_display()} in {self.automation_id}"

    @property
    def wait_text(self):
        for size, word in ((1440, "day"), (60, "hour"), (1, "minute")):
            if self.minutes and self.minutes % size == 0:
                number = self.minutes // size
                return f"{number} {word}{'' if number == 1 else 's'}"
        return "0 minutes"


class Journey(CompanyOwnedModel):
    """One person going through one automation. `turn` tells one birthday, or one cart, from the
    next. The database allows each turn once, so nobody starts twice."""

    class Status(models.TextChoices):
        ACTIVE = "active", "On the way"
        DONE = "done", "Finished"
        LEFT = "left", "Left"

    TONES = {Status.ACTIVE: "info", Status.DONE: "ok", Status.LEFT: "plain"}

    automation = models.ForeignKey(Automation, on_delete=models.CASCADE, related_name="journeys")
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="+")
    turn = models.PositiveBigIntegerField(default=0)
    step = models.ForeignKey(Step, on_delete=models.SET_NULL, null=True, related_name="+")  # next
    due_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status, default=Status.ACTIVE)
    reason = models.CharField(max_length=100, blank=True)
    values = models.JSONField(null=True)  # what came with the event

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["automation", "contact", "turn"], name="one_turn_each")
        ]
        indexes = [models.Index(fields=["automation", "status", "due_at"])]

    def __str__(self):
        return f"{self.contact_id} in {self.automation_id}"

    @property
    def tone(self):
        return self.TONES[self.status]
