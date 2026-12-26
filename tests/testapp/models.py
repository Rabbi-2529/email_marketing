"""Models that exist only while tests run, to exercise the company rules."""

from django.db import models

from apps.core.models import CompanyOwnedModel


class Folder(CompanyOwnedModel):
    name = models.CharField(max_length=50)

    def __str__(self):
        return self.name


class Item(CompanyOwnedModel):
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE, null=True, related_name="items")
    name = models.CharField(max_length=50)

    def __str__(self):
        return self.name
