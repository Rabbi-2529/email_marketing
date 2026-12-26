import uuid

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models

from apps.core.limits import plain_name
from apps.core.models import CompanyOwnedModel, TimeStampedModel

from .fonts import CORNERS, FONTS
from .palettes import DEFAULT, PALETTES, Palette, theme_css

CUSTOM = "custom"
START = PALETTES[DEFAULT][1]

hex_colour = RegexValidator(r"\A#[0-9a-fA-F]{6}\Z", "Use a colour like #1d5fbf.")


def logo_path(branding, filename):
    # A fresh name each time, so browsers never show an old logo from their cache.
    return f"logos/{branding.company_id}/{uuid.uuid4().hex}.png"


def application_logo_path(application, filename):
    return f"logos/application/{uuid.uuid4().hex}.png"


class Application(TimeStampedModel):
    """The name and logo of the whole service. One row, filled in by root."""

    name = models.CharField(
        "Application name",
        max_length=60,
        blank=True,
        validators=[plain_name],
        help_text="Shown on the website, the sign-in page, page titles and the emails we send.",
    )
    logo = models.ImageField(
        upload_to=application_logo_path,
        blank=True,
        help_text="PNG, JPG or WebP, up to 2 MB. Companies keep their own logo in their panel.",
    )
    shows_name = models.BooleanField(
        "Show the name beside the logo",
        default=True,
        help_text="Switch this off if the logo already has the name in it.",
    )

    def __str__(self):
        return self.name

    @classmethod
    def current(cls):
        return cls.objects.first() or cls()

    @property
    def title(self):
        return self.name or settings.PRODUCT_NAME


class Branding(CompanyOwnedModel):
    """How one company's panel looks. Its emails will use the same colours and logo."""

    display_name = models.CharField(
        max_length=60, blank=True, help_text="Shown in the panel. Empty uses the company name."
    )
    logo = models.ImageField(upload_to=logo_path, blank=True)
    palette = models.CharField(
        max_length=20,
        default=DEFAULT,
        choices=[*((key, label) for key, (label, _) in PALETTES.items()), (CUSTOM, "Your own")],
    )
    side = models.CharField("Sidebar", max_length=7, default=START.side, validators=[hex_colour])
    main = models.CharField("Buttons", max_length=7, default=START.main, validators=[hex_colour])
    soft = models.CharField("Highlights", max_length=7, default=START.soft, validators=[hex_colour])
    page = models.CharField("Background", max_length=7, default=START.page, validators=[hex_colour])
    font = models.CharField(
        max_length=20, default="system", choices=[(key, font.label) for key, font in FONTS.items()]
    )
    corners = models.CharField(
        max_length=10, default="soft", choices=[(key, label) for key, (label, _) in CORNERS.items()]
    )

    class Meta:
        verbose_name_plural = "branding"
        constraints = [models.UniqueConstraint(fields=["company"], name="one_branding_per_company")]

    def __str__(self):
        return self.display_name or "Branding"

    @property
    def colours(self):
        if self.palette == CUSTOM:
            return Palette(self.side, self.main, self.soft, self.page)
        return PALETTES.get(self.palette, PALETTES[DEFAULT])[1]

    @property
    def font_url(self):
        return FONTS[self.font].url

    @property
    def css(self):
        return theme_css(self.colours, FONTS[self.font].css, CORNERS[self.corners][1])
