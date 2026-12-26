from django import forms
from django.conf import settings

from .images import clean_logo
from .models import CUSTOM, Application, Branding
from .palettes import Palette, problems

COLOURS = ("side", "main", "soft", "page")


class ThemeForm(forms.ModelForm):
    """The part of the look that can be previewed before saving."""

    class Meta:
        model = Branding
        fields = ["palette", *COLOURS, "font", "corners"]
        widgets = {
            "palette": forms.RadioSelect,
            "font": forms.Select(attrs={"data-select": ""}),
            "corners": forms.Select(attrs={"data-select": ""}),
            **{name: forms.TextInput(attrs={"type": "color"}) for name in COLOURS},
        }

    def clean(self):
        data = super().clean()
        if data.get("palette") == CUSTOM and all(data.get(name) for name in COLOURS):
            palette = Palette(*(data[name] for name in COLOURS))
            for name, message in problems(palette).items():
                self.add_error(name, message)
        return data


LOGO_INPUT = forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"})


class LogoForm(forms.ModelForm):
    remove_logo = forms.BooleanField(required=False, label="Remove the current logo")

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        return clean_logo(logo) if "logo" in self.changed_data and logo else logo

    def save(self, commit=True):
        if self.cleaned_data.get("remove_logo") and "logo" not in self.changed_data:
            self.instance.logo = ""
        return super().save(commit)


class ApplicationForm(LogoForm):
    field_order = ["name", "logo", "remove_logo", "shows_name"]

    class Meta:
        model = Application
        fields = ["name", "logo", "shows_name"]
        widgets = {"logo": LOGO_INPUT}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs["placeholder"] = settings.PRODUCT_NAME
        if not self.instance.logo:
            del self.fields["remove_logo"]


class BrandingForm(LogoForm, ThemeForm):
    class Meta(ThemeForm.Meta):
        fields = ["display_name", "logo", *ThemeForm.Meta.fields]
        widgets = {**ThemeForm.Meta.widgets, "logo": LOGO_INPUT}

    @property
    def colour_fields(self):
        return [self[name] for name in COLOURS]
