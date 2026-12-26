"""Making keys and finding out whose they are."""

import hashlib
import secrets
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from apps.core.lookup import find_by_secret
from apps.core.tenancy import company_context

from .models import RootKey

COMPANY_START, ROOT_START = "em_", "emroot_"


def _digest(text):
    """The keys are long and random, so a plain fast hash is enough."""
    return hashlib.sha256(text.encode()).hexdigest()


def make(key, by):
    """Save a new key. Returns the text to show, which cannot be shown again."""
    start = ROOT_START if isinstance(key, RootKey) else COMPANY_START
    text = start + secrets.token_urlsafe(32)
    key.start, key.digest, key.by = text[: len(start) + 6], _digest(text), by
    key.save()
    return text


def find(request, model):
    """The working key in the Authorization header, or None."""
    kind, _, text = request.headers.get("Authorization", "").partition(" ")
    if kind.lower() != "bearer" or not text.strip():
        return None
    key = find_by_secret(model, digest=_digest(text.strip()), revoked_at=None)
    if key:
        with company_context(getattr(key, "company", None)):
            now = timezone.now()
            old = Q(used_at=None) | Q(used_at__lt=now - timedelta(minutes=1))
            model.objects.filter(old, pk=key.pk).update(used_at=now)
    return key
