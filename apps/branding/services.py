from django.db import transaction

from .models import Application, Branding


def get_branding(company):
    """The active company's branding, or unsaved defaults. Root and visitors get defaults."""
    saved = Branding.objects.first() if company is not None else None
    return saved or Branding(company=company)


def product_name():
    """What root called the service, else PRODUCT_NAME from the settings."""
    return Application.current().title


def save_logo_form(form, old_logo):
    """Save, and drop the replaced picture once the database has forgotten it."""
    with transaction.atomic():
        saved = form.save()
        if old_logo and old_logo != saved.logo.name:
            transaction.on_commit(lambda: saved.logo.storage.delete(old_logo))
    return saved
