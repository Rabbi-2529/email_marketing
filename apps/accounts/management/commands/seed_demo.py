import os
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.billing.access import access_for
from apps.billing.models import Package
from apps.billing.services import give_package
from apps.companies.models import Company
from apps.contacts.demo import add_demo_contacts
from apps.core.tenancy import company_context
from apps.sending.demo import add_demo_domain, add_demo_server
from apps.templates_lib.demo import add_demo_emails

COMPANIES = [("Aarong Craft", "craft", "Business"), ("Dhaka Books", "books", "Starter")]

# Example limits and prices only. Set the real ones in the root console.
PACKAGES = [
    {
        "name": "Free",
        "price": 0,
        "emails": 1000,
        "contacts": 500,
        "users": 1,
        "domains": 1,
        "automations": 0,
    },
    {
        "name": "Starter",
        "price": 1000,
        "emails": 15000,
        "contacts": 5000,
        "users": 5,
        "domains": 1,
        "automations": 3,
        "api": True,
    },
    {
        "name": "Business",
        "price": 3000,
        "emails": 50000,
        "contacts": 25000,
        "users": 10,
        "domains": 5,
        "api": True,
        "ab_testing": True,
        "no_footer": True,
    },
]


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
        for position, values in enumerate(PACKAGES):
            Package.objects.get_or_create(
                name=values["name"], defaults={**values, "position": position}
            )
        add_demo_server()
        for name, slug, package in COMPANIES:
            company, _ = Company.objects.get_or_create(slug=slug, defaults={"name": name})
            if access_for(company).subscription is None:
                give_package(
                    company,
                    Package.objects.get(name=package),
                    is_trial=True,
                    ends_on=timezone.localdate() + timedelta(days=13),
                )
            with company_context(company):
                add_demo_contacts()
                add_demo_domain(company)
                add_demo_emails(company)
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
