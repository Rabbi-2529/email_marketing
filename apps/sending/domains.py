"""Adding, checking and removing sending domains."""

import base64
import logging
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.exceptions import ValidationError
from django.core.validators import validate_domain_name
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.billing.usage import require_room

from . import dnscheck
from .models import Domain, SendingServer
from .providers import SendError, forget_at_ses, register_with_ses

logger = logging.getLogger(__name__)

# Nobody can add DNS records to these, and mail services refuse them as senders.
MAILBOX_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
    "mail.com", "gmx.com", "zoho.com", "yandex.com",
}  # fmt: skip


class DomainError(Exception):
    """The message is written for the person using the panel."""


def clean_domain(text):
    """`https://www.Shop.com/` and `me@shop.com` both mean shop.com."""
    name = text.strip().lower().rstrip("/").rpartition("//")[2].split("/")[0].rpartition("@")[2]
    name = name.removeprefix("www.").rstrip(".")
    try:
        name = name.encode("idna").decode()
        validate_domain_name(name)
    except (UnicodeError, ValidationError):
        raise DomainError("Enter a domain, like shop.com.") from None
    if name in MAILBOX_DOMAINS:
        raise DomainError(f"{name} belongs to a mail provider. Use your own domain.")
    return name


def _new_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), base64.b64encode(public).decode()


def default_server():
    return SendingServer.objects.filter(is_active=True, is_default=True).first()


@transaction.atomic
def add_domain(company, text):
    name = clean_domain(text)
    server = default_server()
    if server is None:
        raise DomainError("Sending is not set up on this platform yet. Ask us to switch it on.")
    if Domain.objects.filter(name=name).exists():
        raise DomainError("You already have this domain.")
    require_room(company, "domains")
    private, public = _new_key()
    return Domain.objects.create(
        name=name,
        server=server,
        selector=f"em{secrets.token_hex(4)}",
        private_key=private,
        public_key=public,
    )


def check_domain(domain):
    """Look at its DNS now, and switch it on when everything is right."""
    now = timezone.now()
    results = dnscheck.check(domain)
    states = {key: item["state"] for key, item in results.items()}
    domain.checks, domain.checked_at, domain.problem = results, now, ""

    if states["dkim"] == dnscheck.OK and not domain.is_claimed:
        try:
            with transaction.atomic():
                Domain.objects.filter(pk=domain.pk).update(is_claimed=True)
            domain.is_claimed = True
        except IntegrityError:
            domain.problem = "Another company here already uses this domain. Contact us."

    all_good = domain.is_claimed and set(states.values()) == {dnscheck.OK}
    if all_good and domain.verified_at is None and domain.server.kind == SendingServer.Kind.SES:
        try:
            if not register_with_ses(domain):
                all_good = False
                domain.problem = (
                    "Your DNS is right. Amazon is confirming it, usually within the hour."
                )
        except SendError as error:
            logger.warning("SES registration of %s: %s", domain.name, error)
            all_good = False
            domain.problem = "The mail service could not add this domain yet. Try again later."

    if all_good:
        domain.verified_at = domain.verified_at or now
        domain.failing_since = None
    elif {dnscheck.MISSING, dnscheck.WRONG} & set(states.values()) and domain.verified_at:
        # No answer at all does not count: that is usually a passing DNS fault.
        domain.failing_since = domain.failing_since or now
    domain.save()
    return domain


def remove_domain(domain):
    if domain.is_claimed and domain.server.kind == SendingServer.Kind.SES:
        forget_at_ses(domain)
    domain.delete()
