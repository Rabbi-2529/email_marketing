import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.companies.models import Company

COMPANIES = [("Aarong Craft", "craft"), ("Dhaka Books", "books")]


class Command(BaseCommand):
    help = "Create demo accounts for local testing. Never changes accounts that already exist."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Demo data is for local development only.")
        password = os.environ.get("DEMO_PASSWORD", "")
        if not password:
            raise CommandError("Set DEMO_PASSWORD in .env first.")

        if not User.objects.filter(email="root@demo.test").exists():
            User.objects.create_superuser("root@demo.test", password, full_name="Demo Root")
        self.stdout.write("root@demo.test")
        for name, slug in COMPANIES:
            company, _ = Company.objects.get_or_create(slug=slug, defaults={"name": name})
            for role in Role:
                email = f"{role}@{slug}.test"
                if not User.objects.filter(email=email).exists():
                    User.objects.create_user(
                        email,
                        password,
                        company=company,
                        role=role,
                        full_name=f"{slug.title()} {role.label}",
                    )
                self.stdout.write(email)
        self.stdout.write(self.style.SUCCESS("All use DEMO_PASSWORD from .env."))
