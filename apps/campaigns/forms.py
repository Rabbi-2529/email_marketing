from django import forms

from apps.contacts.forms import MANY
from apps.contacts.models import ContactList, Segment
from apps.sending.models import Sender
from apps.templates_lib.models import EmailTemplate

from .models import Campaign


def _many(label):
    return forms.ModelMultipleChoiceField(
        None, required=False, label=label, widget=forms.SelectMultiple(attrs=MANY)
    )


class CampaignForm(forms.ModelForm):
    who = forms.ChoiceField(
        label="Who gets it",
        choices=[("some", "People I choose"), ("everyone", "Everyone in my contacts")],
        widget=forms.Select(attrs={"data-select": "", "data-who": ""}),
    )
    lists = _many("In any of these groups")
    segments = _many("Or in any of these segments")
    not_lists = _many("But not in these groups")
    not_segments = _many("And not in these segments")

    class Meta:
        model = Campaign
        fields = ["name", "email", "sender", "per_hour", "track"]
        widgets = {
            "email": forms.Select(attrs={"data-select": ""}),
            "sender": forms.Select(attrs={"data-select": ""}),
        }
        help_texts = {"name": "Only you see this."}

    field_order = [
        "name", "email", "sender", "who", "lists", "segments", "not_lists", "not_segments",
        "per_hour", "track",
    ]  # fmt: skip

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].queryset = EmailTemplate.objects.filter(is_quick=False).order_by(
            "-updated_at"
        )
        self.fields["sender"].queryset = Sender.objects.all()
        for name in ("email", "sender"):
            self.fields[name].required = True
            self.fields[name].empty_label = "Choose"
        self.fields["who"].initial = "everyone" if self.instance.everyone else "some"
        for name, model in (("lists", ContactList), ("segments", Segment)):
            for field in (name, f"not_{name}"):
                self.fields[field].queryset = model.objects.all()
                self.fields[field].initial = self.instance.audience.get(field, [])

    def clean(self):
        data = super().clean()
        everyone = data.get("who") == "everyone"
        if not everyone and not self.errors and not data.get("lists") and not data.get("segments"):
            self.add_error("lists", "Choose at least one group or segment.")
        self.instance.everyone = everyone
        self.instance.audience = {
            name: [row.pk for row in data.get(name) or []]
            for name in ("lists", "segments", "not_lists", "not_segments")
            if not (everyone and name in ("lists", "segments"))
        }
        return data


class ScheduleForm(forms.Form):
    send_at = forms.DateTimeField(
        label="Send at",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
