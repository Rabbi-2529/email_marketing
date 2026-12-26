from django import forms

from apps.billing.access import access_for
from apps.contacts.forms import MANY
from apps.contacts.models import ContactList, Segment
from apps.sending.models import Sender
from apps.templates_lib.models import EmailTemplate

from .models import Campaign


def _many(label):
    return forms.ModelMultipleChoiceField(
        None, required=False, label=label, widget=forms.SelectMultiple(attrs=MANY)
    )


def _choices(numbers, words):
    return [(n, words.format(n)) for n in numbers]


def add_test_fields(form, company):
    """An A/B test, if the package has it. It is on when there is a second version."""
    if company is None or not access_for(company).has("ab_testing"):
        return
    pick = {"widget": forms.Select(attrs={"data-select": ""})}
    form.fields["subject_b"] = forms.CharField(
        label="Second subject",
        max_length=200,
        required=False,
        help_text="Half of the test group gets this subject instead. The better one goes to "
        "everyone else. Leave it empty for no test.",
    )
    form.fields["test_percent"] = forms.TypedChoiceField(
        label="Test group",
        coerce=int,
        initial=20,
        choices=[*_choices((10, 20, 30, 50), "{}% of the people"), (100, "Everyone, half each")],
        **pick,
    )
    form.fields["test_by"] = forms.ChoiceField(
        label="The better one has more",
        choices=[("opened", "Opens"), ("clicked", "Clicks")],
        **pick,
    )
    form.fields["test_hours"] = forms.TypedChoiceField(
        label="Decide after",
        coerce=int,
        initial=4,
        choices=[(1, "1 hour"), *_choices((2, 4, 8, 24), "{} hours")],
        **pick,
    )
    for name in ("test_percent", "test_by", "test_hours"):
        form.fields[name].required = False
        form.fields[name].empty_value = form.fields[name].initial


def clean_test(form, data):
    if "subject_b" not in form.fields:
        return
    for name in ("test_percent", "test_by", "test_hours"):
        data[name] = data.get(name) or form.fields[name].initial or "opened"
    if data.get("subject_b") and data["subject_b"] == data.get("subject"):
        form.add_error("subject_b", "This is the same as the first subject.")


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

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._add_test(company)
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

    def _add_test(self, company):
        add_test_fields(self, company)
        if "subject_b" not in self.fields:
            return
        others = EmailTemplate.objects.filter(is_quick=False)
        self.fields["email_b"] = forms.ModelChoiceField(
            others, label="Second template", required=False, empty_label="The same template",
            widget=forms.Select(attrs={"data-select": ""}),
        )  # fmt: skip
        self.fields["subject_b"].label = "Second subject, for an A/B test"
        self.initial.setdefault("subject_b", self.instance.subject_b)
        self.initial.setdefault("email_b", self.instance.email_b_id)
        if self.instance.test_percent:
            for name in ("test_percent", "test_by", "test_hours"):
                self.initial.setdefault(name, getattr(self.instance, name))
        names = ["subject_b", "email_b", "test_percent", "test_by", "test_hours"]
        self.order_fields([*self.field_order, *names])

    def clean(self):
        data = super().clean()
        clean_test(self, data)
        if "subject_b" in self.fields:
            is_test = bool(data.get("subject_b") or data.get("email_b"))
            if is_test and not data.get("track"):
                self.add_error("track", "An A/B test needs this, to see which version does better.")
            self.instance.subject_b = data.get("subject_b") or ""
            self.instance.email_b = data.get("email_b")
            self.instance.test_percent = data["test_percent"] if is_test else None
            self.instance.test_by, self.instance.test_hours = data["test_by"], data["test_hours"]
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
