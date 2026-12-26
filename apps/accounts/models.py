from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .managers import MemberManager, UserManager


class User(AbstractBaseUser, PermissionsMixin):
    """Signs in by email. Is either root, with no company, or a member of one company."""

    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150, blank=True)
    company = models.ForeignKey(
        "companies.Company",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    is_root = models.BooleanField(default=False, editable=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now, editable=False)

    objects = UserManager()
    members = MemberManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        ordering = ["email"]
        constraints = [
            models.CheckConstraint(
                name="user_is_root_or_company_member",
                condition=Q(is_root=True, company__isnull=True)
                | Q(is_root=False, is_superuser=False, company__isnull=False),
            )
        ]

    def __str__(self):
        return self.full_name or self.email

    @staticmethod
    def clean_email(email):
        return (email or "").strip().lower()

    def save(self, *args, **kwargs):
        self.email = self.clean_email(self.email)
        super().save(*args, **kwargs)
