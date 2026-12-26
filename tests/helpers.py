from django.utils import timezone

from apps.billing.models import Package
from apps.billing.services import give_package
from apps.companies.models import Company
from apps.core.tenancy import company_context
from apps.sending.domains import add_domain
from apps.sending.models import Sender, SendingServer


def make_package(name="Test", **values):
    return Package.objects.get_or_create(name=name, defaults={"price": 100, **values})[0]


def make_company(name, slug, **limits):
    """A company with a working package. Unlimited unless told otherwise."""
    company = Company.objects.create(name=name, slug=slug)
    package = make_package(f"For {slug}", **limits) if limits else make_package()
    give_package(company, package, is_trial=False, ends_on=None)
    return company


def make_server(**values):
    defaults = {"kind": "smtp", "host": "127.0.0.1", "port": 1, "security": "none"}
    return SendingServer.objects.create(
        **{"name": "Main", "is_default": True, "spf": "include:spf.host.test", **defaults, **values}
    )


def make_sending(company, name="shop.test", server=None):
    """A domain that is ready, with one sender. The company needs no context around this."""
    with company_context(company):
        server = server or make_server()
        domain = add_domain(company, name)
        domain.is_claimed, domain.verified_at = True, timezone.now()
        domain.save()
        sender = Sender.objects.create(name="Shop", email=f"hello@{name}", domain=domain)
    return {"server": server, "domain": domain, "sender": sender}
