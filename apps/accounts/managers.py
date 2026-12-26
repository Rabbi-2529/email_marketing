from django.contrib.auth.base_user import BaseUserManager
from django.db import models

from apps.core.models import scope_to_company


class UserManager(BaseUserManager):
    """Every user. Login needs this; screens listing staff must use `User.members`."""

    use_in_migrations = True

    def _create(self, email, password, **extra):
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, *, company, role, **extra):
        return self._create(email, password, company=company, role=role, **extra)

    def create_superuser(self, email, password=None, **extra):
        """Creates root, the platform owner."""
        return self._create(email, password, is_root=True, is_superuser=True, **extra)

    def get_by_natural_key(self, email):
        return self.get(email=self.model.clean_email(email))


class MemberManager(models.Manager):
    """Only the active company's rows."""

    def get_queryset(self):
        return scope_to_company(super().get_queryset())
