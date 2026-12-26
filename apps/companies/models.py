from django.db import models

from apps.core.models import TimeStampedModel


class Company(TimeStampedModel):
    """One customer of the platform. Packages and subscription states come in Phase 3."""

    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=60, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name
