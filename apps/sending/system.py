"""Our own emails: forgotten passwords and, if root ticks them, invitations and sign-up links.

They go through the mailbox root saved under Password emails, else through EMAIL_URL."""

from django.conf import settings
from django.core.mail import get_connection
from django.core.mail.backends.base import BaseEmailBackend

from apps.branding.services import product_name

from .mail import Email, build
from .models import SystemEmail
from .providers import SendError, connect


class NotSent(OSError):
    """An OSError like the ones of Django's own SMTP backend, so callers need to know only one."""


def mailbox_for(purpose=""):
    """`purpose` is "invitations" or "sign_ups". Empty means a forgotten password."""
    mailbox = SystemEmail.current()
    return mailbox if mailbox and (not purpose or getattr(mailbox, purpose)) else None


def is_ready(purpose=""):
    return bool(mailbox_for(purpose)) or "console" not in settings.SYSTEM_EMAIL_FALLBACK


def deliver(mailbox, messages):
    """Send Django emails through this mailbox, or raise NotSent."""
    try:
        with connect(mailbox) as send:
            for message in messages:
                for to in message.recipients():
                    email = Email(to, message.subject, message.body)
                    raw = build(email, from_name=product_name(), from_email=mailbox.from_email)
                    send(raw, mailbox.from_email, to, "")
    except (SendError, ValueError) as error:
        raise NotSent(str(error)) from error
    return len(messages)


class Backend(BaseEmailBackend):
    def __init__(self, *args, purpose="", **kwargs):
        super().__init__(*args, **kwargs)
        self.purpose = purpose

    def send_messages(self, messages):
        try:
            if mailbox := mailbox_for(self.purpose):
                return deliver(mailbox, messages)
            if settings.SYSTEM_EMAIL_NEEDED and not is_ready(self.purpose):
                raise NotSent("No mailbox is set for this kind of email.")
            return get_connection(settings.SYSTEM_EMAIL_FALLBACK).send_messages(messages)
        except OSError:
            if self.fail_silently:
                return 0
            raise
