from django import template
from django.conf import settings
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext

register = template.Library()

# Line icons drawn on a 24 x 24 grid.
ICONS = {
    "play": '<path d="M7 4l13 8-13 8z"/>',
    "home": '<path d="M3 11l9-8 9 8"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
    "users": '<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6"/>'
    '<path d="M16 4.3a4 4 0 010 7.4"/><path d="M18.500 15.500c2.200.8 3.500 2.700 3.500 5.500"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.500-3.200 7.700-8 9-4.800-1.300-8-4.500-8-9V6z"/>'
    '<path d="M9 12l2 2 4-4"/>',
    "palette": '<path d="M12 3a9 9 0 100 18c1.500 0 2-1 2-2 0-1.500 1-2 2.500-2H18a3 3 0 003-3'
    'c0-6-4-11-9-11z"/><circle cx="7.500" cy="11.500" r="1"/><circle cx="11" cy="7.500" r="1"/>'
    '<circle cx="15.500" cy="8.500" r="1"/>',
    "team": '<rect x="3" y="4" width="18" height="16" rx="2"/>'
    '<circle cx="9" cy="10.500" r="2.200"/>'
    '<path d="M5.500 16.500c.5-2 1.800-3 3.500-3s3 1 3.500 3M15 9.500h3M15 13.500h3"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11M4 6h.010M4 12h.010M4 18h.010"/>',
    "tag": '<path d="M4 4h8l8.500 8.500-8 8L4 12z"/><circle cx="8.500" cy="8.500" r="1.200"/>',
    "filter": '<path d="M4 5h16l-6.500 7.500V19l-3 1.500v-8z"/>',
    "fields": '<rect x="3" y="4" width="18" height="6" rx="1.500"/>'
    '<rect x="3" y="14" width="18" height="6" rx="1.500"/>',
    "upload": '<path d="M12 15V4M7.500 8.500L12 4l4.500 4.500M4 15v5h16v-5"/>',
    "download": '<path d="M12 4v11M7.500 10.500L12 15l4.500-4.500M4 15v5h16v-5"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 7 9-7"/>',
    "phone": '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 18h2"/>',
    "screen": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "send": '<path d="M21 3L10 14M21 3l-7 18-4-7-7-4z"/>',
    "megaphone": '<path d="M4 10v4h3l9 5V5l-9 5z"/><path d="M19 9.500a3.500 3.500 0 010 5"/>'
    '<path d="M7 14l1.500 5h2.500l-1-4"/>',
    "key": '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>',
    "chart": '<path d="M4 20h16"/><path d="M7 20v-7M12 20V5M17 20v-10"/>',
    "block": '<circle cx="12" cy="12" r="9"/><path d="M5.700 5.700l12.600 12.600"/>',
    "card": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h4"/>',
    "building": '<path d="M5 21V4h9v17"/><path d="M14 9h5v12"/><path d="M3 21h18"/>'
    '<path d="M8.500 8h2M8.500 12h2M8.500 16h2"/>',
    "box": '<path d="M12 3l8 4.500v9L12 21l-8-4.500v-9z"/>'
    '<path d="M4 7.500l8 4.500 8-4.500M12 12v9"/>',
    "calendar": '<rect x="4" y="5" width="16" height="16" rx="2"/>'
    '<path d="M4 10h16M8 3v4M16 3v4"/>',
    "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2'
    'M5 5l1.400 1.400M17.600 17.600L19 19M5 19l1.400-1.400M17.600 6.400L19 5"/>',
    "moon": '<path d="M20 14.500A8.500 8.500 0 019.500 4a8.500 8.500 0 1010.500 10.500z"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.500-6 8-6s8 2 8 6"/>',
    "logout": '<path d="M10 4H5v16h5"/><path d="M15 8l4 4-4 4M19 12H9"/>',
    "bolt": '<path d="M13 3L5 14h6l-1 7 8-11h-6z"/>',
    "clock": '<circle cx="12" cy="12" r="8"/><path d="M12 8v4.500l3 2"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "check": '<path d="M5 12.500l4.500 4.500L19 7.500"/>',
    "chevron": '<path d="M7 10l5 5 5-5"/>',
}


@register.simple_tag
def icon(name):
    return format_html(
        '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">{}</svg>',
        mark_safe(ICONS[name]),  # noqa: S308 - our own constant, never user input
    )


@register.simple_tag(takes_context=True)
def can(context, permission):
    return context["request"].user.can(permission)


@register.filter
def money(amount):
    text = f"{amount:,.2f}".removesuffix(".00")
    return f"{settings.CURRENCY_SYMBOL}{text}"


@register.filter
def limit(value):
    return gettext("Unlimited") if value is None else f"{value:,}"


@register.filter
def initials(user):
    words = (user.full_name or user.email).split()
    return "".join(word[0] for word in words[:2]).upper()
