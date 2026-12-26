import os
import uuid

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinLengthValidator
from django.db import models
from django.db.models import Exists, OuterRef

from apps.core.models import CompanyManager, CompanyOwnedModel, CompanyQuerySet


def clean_email(email):
    return (email or "").strip().lower()


class ContactQuerySet(CompanyQuerySet):
    def with_blocked(self):
        """Adds `blocked`: why this address may not be emailed, or None."""
        reason = Suppression.objects.filter(email=OuterRef("email")).values("reason")[:1]
        return self.annotate(blocked=models.Subquery(reason))

    def sendable(self):
        """Everyone a campaign may email. All sending must go through this."""
        return self.filter(~Exists(Suppression.objects.filter(email=OuterRef("email"))))


class ContactManager(CompanyManager.from_queryset(ContactQuerySet)):
    pass


class Contact(CompanyOwnedModel):
    class Source(models.TextChoices):
        MANUAL = "manual", "Added by hand"
        IMPORT = "import", "Import"
        API = "api", "API"

    email = models.EmailField()
    first_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    data = models.JSONField(default=dict, blank=True)  # the company's own fields, by key
    source = models.CharField(max_length=10, choices=Source, default=Source.MANUAL)

    objects = ContactManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company", "email"],
                name="contact_email_once_per_company",
                violation_error_message="You already have a contact with this email.",
            )
        ]
        indexes = [models.Index(fields=["company", "-id"])]

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        self.email = clean_email(self.email)
        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()


class NamedModel(CompanyOwnedModel):
    name = models.CharField(max_length=80)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return self.name


def once_per_company(name, field="name"):
    return models.UniqueConstraint(
        fields=["company", field],
        name=name,
        violation_error_message="You already have one with this name.",
    )


class ContactList(NamedModel):
    """A group people are put in, such as `Newsletter`."""

    description = models.CharField(max_length=200, blank=True)

    class Meta(NamedModel.Meta):
        constraints = [once_per_company("list_name_once_per_company")]


class Tag(NamedModel):
    """A short label, such as `VIP`."""

    class Meta(NamedModel.Meta):
        constraints = [once_per_company("tag_name_once_per_company")]


class ListMember(CompanyOwnedModel):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="memberships")
    is_import = models.BooleanField(default=False)  # came with a file
    group = models.ForeignKey(ContactList, on_delete=models.CASCADE, related_name="members")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "contact"], name="in_a_list_once")]

    def __str__(self):
        return f"{self.contact_id} in {self.group_id}"


class TagMember(CompanyOwnedModel):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="taggings")
    is_import = models.BooleanField(default=False)  # came with a file
    group = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="members")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "contact"], name="tagged_once")]

    def __str__(self):
        return f"{self.contact_id} tagged {self.group_id}"


class CustomField(CompanyOwnedModel):
    """An extra detail this company keeps, such as `Birthday`.

    The key goes into emails as {{key}}, so it never changes. A removed field is only
    hidden, which keeps its key from being used again for something else.
    """

    class Kind(models.TextChoices):
        TEXT = "text", "Text"
        NUMBER = "number", "Number"
        DATE = "date", "Date"

    label = models.CharField("Name", max_length=60, validators=[MinLengthValidator(2)])
    key = models.SlugField(max_length=60, editable=False)
    kind = models.CharField("Type", max_length=10, choices=Kind, default=Kind.TEXT)
    is_removed = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["pk"]
        constraints = [once_per_company("field_key_once_per_company", "key")]

    def __str__(self):
        return self.label


class Segment(NamedModel):
    """People who match rules, worked out fresh every time it is used."""

    match_all = models.BooleanField(default=True)
    rules = models.JSONField(default=list)

    class Meta(NamedModel.Meta):
        constraints = [once_per_company("segment_name_once_per_company")]


class Suppression(CompanyOwnedModel):
    """An address this company may not email. Kept even if the contact is deleted, so
    importing the person again cannot bring them back."""

    class Reason(models.TextChoices):
        UNSUBSCRIBED = "unsubscribed", "Unsubscribed"
        BOUNCED = "bounced", "Bounced"
        COMPLAINED = "complained", "Marked as spam"
        MANUAL = "manual", "Blocked by you"

    # Only the person can undo the other two, by subscribing again.
    REMOVABLE = (Reason.MANUAL, Reason.BOUNCED)

    email = models.EmailField()
    reason = models.CharField(max_length=15, choices=Reason, default=Reason.MANUAL)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company", "email"],
                name="blocked_once_per_company",
                violation_error_message="This address is already blocked.",
            )
        ]

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        self.email = clean_email(self.email)
        super().save(*args, **kwargs)


class PrivateStorage(FileSystemStorage):
    """Files that are never served. The folder is looked up each time, so tests can move it."""

    @property
    def base_location(self):
        return settings.PRIVATE_ROOT

    @property
    def location(self):
        return os.path.abspath(self.base_location)


def private_storage():
    return PrivateStorage()


def import_path(job, filename):
    return f"imports/{job.company_id}/{uuid.uuid4().hex}.{job.kind}"


class ImportJob(CompanyOwnedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Not started"
        WAITING = "waiting", "Waiting"
        RUNNING = "running", "Running"
        DONE = "done", "Finished"
        FAILED = "failed", "Failed"

    file = models.FileField(upload_to=import_path, storage=private_storage)
    kind = models.CharField(max_length=4)  # csv or xlsx
    file_name = models.CharField(max_length=200)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    consent = models.CharField(max_length=300)  # the statement they agreed to
    mapping = models.JSONField(default=list)  # one target per column
    lists = models.ManyToManyField(ContactList, through="ImportList", related_name="+")
    tag_name = models.CharField(max_length=80, blank=True)
    update_existing = models.BooleanField(default=True)

    status = models.CharField(max_length=10, choices=Status, default=Status.DRAFT)
    rows_total = models.PositiveIntegerField(default=0)
    rows_done = models.PositiveIntegerField(default=0)
    added = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    unchanged = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return self.file_name

    @property
    def percent(self):
        return min(100 * self.rows_done // self.rows_total, 100) if self.rows_total else 0

    @property
    def tone(self):
        return {"done": "ok", "failed": "bad"}.get(self.status, "info")

    @property
    def is_busy(self):
        return self.status in (self.Status.WAITING, self.Status.RUNNING)


class ImportList(CompanyOwnedModel):
    job = models.ForeignKey(ImportJob, on_delete=models.CASCADE, related_name="+")
    group = models.ForeignKey(ContactList, on_delete=models.CASCADE, related_name="+")

    def __str__(self):
        return f"{self.job_id} into {self.group_id}"


class ImportProblem(CompanyOwnedModel):
    job = models.ForeignKey(ImportJob, on_delete=models.CASCADE, related_name="problems")
    row = models.PositiveIntegerField()
    value = models.CharField(max_length=254, blank=True)
    text = models.CharField(max_length=200)
    skipped = models.BooleanField(default=True)  # False: imported, but one detail left out

    class Meta:
        ordering = ["row", "pk"]

    def __str__(self):
        return f"Row {self.row}: {self.text}"
