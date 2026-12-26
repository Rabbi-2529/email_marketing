"""Is this restored copy whole? deploy/test-restore.sh runs it on a copy of the last backup."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.accounts.models import User
from apps.branding.models import Branding
from apps.campaigns.models import Campaign, Recipient
from apps.companies.models import Company
from apps.contacts.models import Contact
from apps.sending.models import Domain, SendingServer


class Command(BaseCommand):
    help = "Check a restored database and its files. Changes nothing."

    def add_arguments(self, parser):
        parser.add_argument("--media", type=Path, required=True, help="the restored media folder")

    def handle(self, *args, media, **options):
        problems = []
        executor = MigrationExecutor(connection)
        waiting = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if waiting:
            problems.append(f"{len(waiting)} migrations are missing")
        if not User.objects.filter(is_root=True).exists():
            problems.append("there is no root user")
        try:  # reading them opens their secrets, which needs the right ENCRYPTION_KEYS
            servers = len(list(SendingServer.objects.all()))
            domains = len(list(Domain.all_objects.all()))
        except Exception as error:
            raise CommandError(f"The saved secrets do not open: {error}") from None
        for logo in Branding.all_objects.exclude(logo="").values_list("logo", flat=True):
            if not (media / logo).is_file():
                problems.append(f"the picture {logo} is missing")
        counts = {
            "companies": Company.objects.count(),
            "contacts": Contact.all_objects.count(),
            "campaigns": Campaign.all_objects.count(),
            "recipients": Recipient.all_objects.count(),
            "sending servers": servers,
            "domains": domains,
        }
        self.stdout.write(", ".join(f"{n:,} {name}" for name, n in counts.items()))
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("The backup is whole."))
