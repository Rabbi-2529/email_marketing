"""Personal links in campaign emails. The code in them is signed, so nobody can guess
another person's link."""

import re
from html import unescape

from django.conf import settings
from django.core import signing
from django.urls import reverse

from apps.companies.models import Company
from apps.core.tenancy import company_context
from apps.sending.models import Message

from .models import Recipient

SIGNER = signing.Signer(salt="campaigns.links", sep=".")


def code_for(person):
    """For a Recipient, or a Message sent through the API."""
    ident = f"m{person.uid}" if isinstance(person, Message) else person.pk
    return SIGNER.sign(f"{person.company_id}-{ident}")


def find(code):
    """(company, Recipient or Message). Raises BadSignature, also when it is deleted."""
    company_id, _, ident = SIGNER.unsign(code).partition("-")
    company = Company.objects.filter(pk=company_id).first()
    if company:
        with company_context(company):
            if ident.startswith("m"):
                person = Message.objects.filter(uid=ident[1:]).first()
            else:
                rows = Recipient.objects.select_related("campaign", "contact")
                person = rows.filter(pk=ident).first()
        if person:
            return company, person
    raise signing.BadSignature("It is gone.")


HREF = re.compile(r'(<a [^>]*?href=")(https?://[^"]+)"')
CODE = "{{_code}}"  # filled in for each person, like their name


def links_in(compiled):
    """The addresses an email leads to, each once, in order."""
    found = [unescape(m[2]) for part in compiled.parts for m in HREF.finditer(part[1])]
    return list(dict.fromkeys(found))


def add_tracking(compiled, links):
    """Send every link past us, and add the picture that shows opens. The plain text version
    keeps its real links, since people read those."""
    numbers = {url: number for number, url in enumerate(links, 1)}
    start = settings.SITE_URL + "/c/" + CODE

    def replace(match):
        number = numbers.get(unescape(match[2]))
        return f'{match[1]}{start}/{number}/"' if number else match[0]

    compiled.parts = [(who, HREF.sub(replace, html), text) for who, html, text in compiled.parts]
    pixel = (
        f'<img src="{settings.SITE_URL}/o/{CODE}.gif" width="1" height="1" alt="" '
        'style="display:block;width:1px;height:1px;border:0">'
    )
    compiled.bottom = compiled.bottom.replace("</body>", f"{pixel}</body>")


def unsubscribe_url(code):
    return settings.SITE_URL + reverse("campaigns:unsubscribe", args=[code])


def unsubscribe_headers(code):
    """The Unsubscribe button Gmail and others show beside the sender (RFC 8058)."""
    return {
        "List-Unsubscribe": f"<{unsubscribe_url(code)}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
