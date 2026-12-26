from django.conf import settings
from django.db import models

from apps.core.models import CompanyOwnedModel, TimeStampedModel

SCOPES = {
    "messages.send": "Send emails and see what became of them",
    "contacts.read": "See contacts, lists, tags and segments",
    "contacts.write": "Add, change, import and delete contacts",
    "templates.read": "See and fill in designs",
    "campaigns.read": "See campaigns and their results",
    "campaigns.write": "Make and change draft campaigns",
    "campaigns.send": "Send, schedule, pause and stop campaigns",
    "webhooks.manage": "Manage webhooks",
}


class KeyFields(TimeStampedModel):
    """The key itself is shown once and never stored, only its hash."""

    name = models.CharField(max_length=60, help_text="Where you use it, for example Web shop.")
    start = models.CharField(max_length=16, editable=False)  # enough to recognise it
    digest = models.CharField(max_length=64, unique=True, editable=False)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+",
        editable=False,
    )  # fmt: skip
    used_at = models.DateTimeField(null=True, editable=False)
    revoked_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        abstract = True
        ordering = ["-pk"]

    def __str__(self):
        return self.name


class ApiKey(CompanyOwnedModel, KeyFields):
    scopes = models.JSONField(default=list)

    class Meta(KeyFields.Meta):
        pass

    @property
    def scope_names(self):
        return [SCOPES[scope] for scope in self.scopes if scope in SCOPES]


class RootKey(KeyFields):
    """Root's own key, to create companies and give them packages."""


class SavedAnswer(CompanyOwnedModel):
    """What we answered to a request with an Idempotency-Key, to give the same answer again."""

    key = models.CharField(max_length=100)
    mark = models.CharField(max_length=64)  # hash of the request, to notice a different one
    status = models.PositiveSmallIntegerField(default=0)
    answer = models.JSONField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "key"], name="answer_once")]

    def __str__(self):
        return self.key
