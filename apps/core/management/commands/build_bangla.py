"""Builds locale/bn/LC_MESSAGES/django.mo from the .po beside it.

Django's own compilemessages needs the gettext programs, which Windows does not have.
"""

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Build the Bangla texts after changing django.po."

    def handle(self, *args, **options):
        import polib  # only on developers' computers

        for folder in settings.LOCALE_PATHS:
            for path in folder.glob("*/LC_MESSAGES/django.po"):
                texts = polib.pofile(str(path))
                texts.save_as_mofile(str(path.with_suffix(".mo")))
                self.stdout.write(f"{path.parent.parent.name}: {len(texts)} texts")
