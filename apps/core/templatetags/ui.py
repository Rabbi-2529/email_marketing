from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()

# Line icons drawn on a 24 x 24 grid.
ICONS = {
    "home": '<path d="M3 11l9-8 9 8"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
    "users": '<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-6 7-6s7 2 7 6"/>'
    '<path d="M16 4.3a4 4 0 010 7.4"/><path d="M18.500 15.500c2.200.8 3.500 2.700 3.500 5.500"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.500-3.200 7.700-8 9-4.800-1.300-8-4.500-8-9V6z"/>'
    '<path d="M9 12l2 2 4-4"/>',
    "palette": '<path d="M12 3a9 9 0 100 18c1.500 0 2-1 2-2 0-1.500 1-2 2.500-2H18a3 3 0 003-3'
    'c0-6-4-11-9-11z"/><circle cx="7.500" cy="11.500" r="1"/><circle cx="11" cy="7.500" r="1"/>'
    '<circle cx="15.500" cy="8.500" r="1"/>',
    "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2'
    'M5 5l1.400 1.400M17.600 17.600L19 19M5 19l1.400-1.400M17.600 6.400L19 5"/>',
    "moon": '<path d="M20 14.500A8.500 8.500 0 019.500 4a8.500 8.500 0 1010.500 10.500z"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.500-6 8-6s8 2 8 6"/>',
    "logout": '<path d="M10 4H5v16h5"/><path d="M15 8l4 4-4 4M19 12H9"/>',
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
def initials(user):
    words = (user.full_name or user.email).split()
    return "".join(word[0] for word in words[:2]).upper()
