"""Personal details in emails: {{first_name}}, or {{first_name|friend}} with a fallback."""

import re
from datetime import date
from html import escape, unescape
from urllib.parse import quote

from django.conf import settings

from apps.contacts.services import active_fields
from apps.contacts.values import show_value

# {{@name}} is the same detail inside a link. Only our own code writes it.
TAG = re.compile(r"\{\{\s*(@?)([a-z0-9_]+)\s*(?:\|([^{}|]*))?\}\}")

STANDARD = {
    "first_name": "First name",
    "last_name": "Last name",
    "email": "Email",
    "phone": "Phone",
    "company": "Your company name",
}


def available():
    """{key: label} of everything an email may show."""
    return {**STANDARD, **{field.key: field.label for field in active_fields()}}


def unknown(text, known):
    return sorted({key for _, key, _ in TAG.findall(text or "") if key not in known})


def values_for(contact, company, fields, unsubscribe_url):
    values = {field.key: show_value(field.kind, contact.data.get(field.key)) for field in fields}
    return values | {
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "email": contact.email,
        "phone": contact.phone,
        "company": company.name,
        "unsubscribe_url": unsubscribe_url,
    }


EXAMPLES = {"cart_total": "৳ 1,250", "cart_items": "2 items", "cart_id": "A100"}


def sample_values(company, columns=()):
    """An invented person, since people who may edit emails may not see real contacts."""
    examples = {"text": "Dhaka", "number": "25", "date": date.today().strftime("%d %b %Y")}
    more = {name: EXAMPLES.get(name, f"({name.replace('_', ' ')})") for name in columns}
    return (
        {field.key: examples[field.kind] for field in active_fields()}
        | more
        | {
            "first_name": "Nadia",
            "last_name": "Ahmed",
            "email": "nadia@example.com",
            "phone": "01700000000",
            "company": company.name,
            "unsubscribe_url": f"{settings.SITE_URL}/unsubscribe/example/",
        }
    )


MOST_FILLED = 1_000_000  # letters that details may add to one email


class TooLong(ValueError):
    pass


def _measured(replace):
    """A few letters of a text can stand for a long detail, thousands of times."""
    added = 0

    def one(match):
        nonlocal added
        text = replace(match)
        added += len(text)
        if added > MOST_FILLED:
            raise TooLong("The email gets too long with these details.")
        return text

    return one


def fill_html(html, values):
    def replace(match):
        in_link, key, fallback = match.groups()
        value, fallback = str(values.get(key) or ""), (fallback or "").strip()
        if in_link:
            return quote(value or unescape(fallback), safe="")
        return escape(value) or fallback  # the fallback was escaped with the text around it

    return TAG.sub(_measured(replace), html)


def fill_text(text, values):
    def replace(match):
        in_link, key, fallback = match.groups()
        value = str(values.get(key) or "") or (fallback or "").strip()
        return quote(value, safe="") if in_link else value

    return TAG.sub(_measured(replace), text)


SECRET = r"\{\{\s*@?unsubscribe_url\s*(?:\|[^{}|]*)?\}\}"
ALONE = re.compile(rf"""\bhref\s?=\s?(["']){SECRET}\1|(?<!\S){SECRET}(?!\S)""")


def leaks_unsubscribe(text):
    """Is the unsubscribe address inside another one, such as a picture's? Then the picture's
    server would learn it. It may only be a link of its own, or stand alone in plain text."""
    return bool(re.search(SECRET, ALONE.sub("", text)))


def in_links(url):
    """Mark the details inside a link, so they are encoded for one."""
    return TAG.sub(lambda m: m[0].replace(m[2], f"@{m[2]}", 1), url)
