import uuid

from django.conf import settings
from django.db import models

from apps.core.models import CompanyOwnedModel


class EmailKind(models.TextChoices):
    NEWSLETTER = "newsletter", "Newsletter"
    OFFER = "offer", "Offer"
    LAUNCH = "launch", "Product launch"
    WELCOME = "welcome", "Welcome"
    EVENT = "event", "Event invitation"
    ORDER = "order", "Order update"
    CART = "cart", "Abandoned cart"
    FEEDBACK = "feedback", "Feedback request"
    FESTIVAL = "festival", "Festival greeting"
    COMEBACK = "comeback", "We miss you"
    NEWS = "news", "Announcement"
    PLAIN = "plain", "Plain text"


class EmailTemplate(CompanyOwnedModel):
    name = models.CharField(max_length=100)
    kind = models.CharField("Type", max_length=20, choices=EmailKind)
    subject = models.CharField(max_length=200, blank=True)
    preheader = models.CharField(max_length=200, blank=True)
    design = models.JSONField(default=dict)
    # Goes up with every save, so two people cannot silently overwrite each other.
    revision = models.PositiveIntegerField(default=1)
    # Written on the Send Email page for one sending, so it stays out of the list of designs.
    is_quick = models.BooleanField(default=False)
    columns = models.JSONField(default=list)  # more details it may use, from an automation
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def __str__(self):
        return self.name


class SavedBlock(CompanyOwnedModel):
    """A block kept for use in other emails."""

    name = models.CharField(max_length=80)
    block = models.JSONField()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


def picture_path(picture, filename):
    return f"pictures/{picture.company_id}/{uuid.uuid4().hex}.{picture.extension}"


class Picture(CompanyOwnedModel):
    """An image for emails. Never deleted while emails may still show it."""

    file = models.ImageField(upload_to=picture_path, width_field="width", height_field="height")
    name = models.CharField(max_length=120)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-pk"]

    extension = "png"

    def __str__(self):
        return self.name

    @property
    def url(self):
        return settings.SITE_URL + self.file.url
