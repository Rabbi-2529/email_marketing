"""How often something may happen, and what a name may look like."""

import re

from django.core.cache import cache
from django.core.exceptions import ValidationError


def too_often(key, most, seconds=3600):
    """Counts this time too. True once it happened more than `most` times in `seconds`."""
    cache.add(key, 0, seconds)
    try:
        return cache.incr(key) > most
    except ValueError:  # it ran out between the two lines
        return False


LINK = re.compile(r"://|www\.|[\x00-\x1f\x7f<>\u2028\u2029]", re.I)


def plain_name(value):
    """Names go into emails we send ourselves, so nobody may hide a message or a link in one."""
    if LINK.search(value or ""):
        raise ValidationError("Use a plain name, without links or line breaks.")
