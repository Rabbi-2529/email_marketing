"""Personal links in campaign emails. The code in them is signed, so nobody can guess
another person's link."""

import re
from html import unescape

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
