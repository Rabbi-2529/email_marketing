"""Our own emails: invitations, sign-up links, forgotten passwords and problem reports.

They go through the server root chose in the panel, else through EMAIL_URL."""

from django.conf import settings
from django.core.mail import get_connection
from django.core.mail.backends.base import BaseEmailBackend

from apps.branding.services import product_name

from .mail import Email, build
from .models import SystemEmail
from .providers import SendError, connect


class NotSent(OSError):
    """An OSError like the ones of Django's own SMTP backend, so callers need to know only one."""


def is_ready():
    return bool(SystemEmail.current()) or "console" not in settings.SYSTEM_EMAIL_FALLBACK


class Backend(BaseEmailBackend):
    def send_messages(self, messages):
        try:
            return self._send(messages)
        except OSError:
            if self.fail_silently:
                return 0
            raise

    def _send(self, messages):
        chosen = SystemEmail.current()
        if chosen is None:
            if settings.SYSTEM_EMAIL_NEEDED and not is_ready():
                raise NotSent("No mail server is set for our own emails.")
            return get_connection(settings.SYSTEM_EMAIL_FALLBACK).send_messages(messages)
        sent = 0
        try:
            with connect(chosen.server) as send:
                for message in messages:
                    for to in message.recipients():
                        email = Email(to, message.subject, message.body)
                        raw = build(email, from_name=product_name(), from_email=chosen.from_email)
                        send(raw, chosen.from_email, to, "")
                    sent += 1
        except (SendError, ValueError) as error:
            raise NotSent(str(error)) from error
        return sent
