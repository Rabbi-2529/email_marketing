"""Personal links in campaign emails. The code in them is signed, so nobody can guess
another person's link."""

from django.conf import settings
from django.core import signing
from django.urls import reverse

from apps.companies.models import Company

SIGNER = signing.Signer(salt="campaigns.links", sep=".")


def code_for(recipient):
    return SIGNER.sign(f"{recipient.company_id}-{recipient.pk}")


def read_code(code):
    """(company, recipient id). Raises BadSignature."""
    company_id, _, recipient_id = SIGNER.unsign(code).partition("-")
    company = Company.objects.filter(pk=company_id).first()
    if company is None:
        raise signing.BadSignature("The company is gone.")
    return company, int(recipient_id)


def unsubscribe_url(code):
    return settings.SITE_URL + reverse("campaigns:unsubscribe", args=[code])


def unsubscribe_headers(code):
    """The Unsubscribe button Gmail and others show beside the sender (RFC 8058)."""
    return {
        "List-Unsubscribe": f"<{unsubscribe_url(code)}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
