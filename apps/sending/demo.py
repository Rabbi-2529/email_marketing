"""A local sending setup for testing without a mail service. Run the inbox with:
python -m aiosmtpd -n -l 127.0.0.1:2525
"""

from django.utils import timezone

from .domains import add_domain
from .models import Domain, Sender, SendingServer


def add_demo_server():
    if not SendingServer.objects.exists():
        SendingServer.objects.create(
            name="Local test inbox",
            kind="smtp",
            host="127.0.0.1",
            port=2525,
            security="none",
            spf="include:spf.example.com",
            is_default=True,
        )


def add_demo_domain(company):
    """example.com names can never be real, so this one is marked ready by hand."""
    if Domain.objects.exists():
        return
    domain = add_domain(company, f"{company.slug}.example.com")
    Domain.objects.filter(pk=domain.pk).update(is_claimed=True, verified_at=timezone.now())
    Sender.objects.create(name=company.name, email=f"hello@{domain.name}", domain=domain)
