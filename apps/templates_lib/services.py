from django.conf import settings

from apps.billing.access import access_for
from apps.branding.services import get_branding

from .blocks import Cleaner, clean_subject
from .models import EmailTemplate
from .render import CLIPPED_AT, Look, compile_email


def last_address():
    """The postal address this company used last, so nobody types it twice."""
    for email in EmailTemplate.objects.order_by("-updated_at")[:20]:
        for block in email.design.get("blocks", []):
            if block["type"] == "footer" and block.get("address"):
                return block["address"]
    return ""


class Draft:
    """A design as the browser sent it, or as stored: checked, and ready to show or send."""

    def __init__(self, company, design, subject, preheader, columns=()):
        self.company = company
        cleaner = Cleaner(columns)
        self.subject, self.preheader = clean_subject(cleaner, subject, preheader)
        self.design = cleaner.design(design)
        self.problems, self.pictures = cleaner.problems, cleaner.pictures

    def compile(self, **options):
        no_line = access_for(self.company).has("no_footer")
        return compile_email(
            self.design,
            subject=self.subject,
            preheader=self.preheader,
            look=Look.of(self.company, get_branding(self.company), self.design["settings"]),
            pictures=self.pictures,
            our_name="" if no_line else settings.PRODUCT_NAME,
            **options,
        )

    @staticmethod
    def too_long(html):
        return len(html.encode()) > CLIPPED_AT
