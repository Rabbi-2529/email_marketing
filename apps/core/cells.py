"""Pieces shown inside table cells."""

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html


def when_text(moment):
    return date_format(timezone.localtime(moment), "j M Y, g:i a") if moment else "Never"


def when(moment):
    return format_html('<span class="when">{}</span>', when_text(moment))


def day(value, empty=""):
    return date_format(value, "j M Y") if value else empty


def badge(text, tone):
    return format_html('<span class="badge badge-{}">{}</span>', tone, text)


def link(text, url):
    return format_html('<a class="cell-link" href="{}">{}</a>', url, text)


def edit_button(url):
    return format_html('<a class="btn btn-small" href="{}">Edit</a>', url)


def company_link(company, url):
    """A company's name beside its first letter."""
    return format_html(
        '<a class="who" href="{}"><span class="avatar" aria-hidden="true">{}</span>{}</a>',
        url,
        company.name[:1].upper(),
        company.name,
    )
