"""A text field that is stored encrypted, for passwords and keys we must be able to use."""

import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models


@lru_cache(maxsize=8)
def _box(keys, secret):
    if not keys:  # local development and tests only; production refuses to start without one
        keys = [base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())]
    return MultiFernet([Fernet(key) for key in keys])


def _current_box():
    return _box(tuple(settings.ENCRYPTION_KEYS), settings.SECRET_KEY)


def encrypt(text):
    return _current_box().encrypt(text.encode()).decode() if text else ""


def decrypt(token):
    if not token:
        return ""
    try:
        return _current_box().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ImproperlyConfigured(
            "A stored secret cannot be opened. Put the key it was saved with in ENCRYPTION_KEYS."
        ) from None


class EncryptedTextField(models.TextField):
    def from_db_value(self, value, expression, connection):
        return decrypt(value)

    def get_prep_value(self, value):
        return encrypt(super().get_prep_value(value))
