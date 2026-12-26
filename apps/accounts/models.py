from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .managers import MemberManager, UserManager
from .permissions import ROLE_PERMISSIONS, Role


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
    role = models.CharField(max_length=10, choices=Role, blank=True)
    is_root = models.BooleanField(default=False, editable=False)
    theme = models.CharField(
        "Light or dark",
        max_length=10,
        default="system",
        choices=[("system", "Same as my device"), ("light", "Light"), ("dark", "Dark")],
    )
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
            ),
            models.CheckConstraint(
                name="user_role_only_for_members",
                condition=Q(is_root=True, role="")
                | Q(is_root=False, role__in=["owner", "manager", "editor", "viewer"]),
            ),
        ]

    def __str__(self):
        return self.full_name or self.email

    @staticmethod
    def clean_email(email):
        return (email or "").strip().lower()

    def save(self, *args, **kwargs):
        self.email = self.clean_email(self.email)
        super().save(*args, **kwargs)

    def can(self, permission):
        """Company permissions. Root has none: it runs the platform, not a company's email."""
        return permission in ROLE_PERMISSIONS.get(self.role, ())

    @property
    def is_invited(self):
        """Added by an owner but has not chosen a password yet."""
        return not self.has_usable_password()


class LoginActivity(models.Model):
    """Every sign-in attempt. Also what the sign-in limit counts."""

    email = models.CharField(max_length=254)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE, null=True, related_name="+"
    )
    success = models.BooleanField()
    ip = models.GenericIPAddressField(null=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = models.Manager()
    in_company = MemberManager()

    class Meta:
        ordering = ["-pk"]
        verbose_name_plural = "login activity"
        indexes = [
            models.Index(fields=["ip", "created_at"]),
            models.Index(fields=["company", "-id"]),
        ]

    def __str__(self):
        return f"{self.email} {'ok' if self.success else 'failed'}"
