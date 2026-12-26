from django import forms

from apps.contacts.models import ContactList, CustomField, Tag
from apps.sending.models import Sender
from apps.templates_lib.models import EmailKind, EmailTemplate

from .models import Automation, Step
from .services import CART_DETAILS

PICK = {"data-select": ""}
UNITS = ((1440, "days"), (60, "hours"), (1, "minutes"))
Trigger = Automation.Trigger

# Which fields matter for which trigger. The page hides the others.
SHOWS = {
    "group": "list", "tag": "tag", "field": "date", "days_before": "date", "at_hour": "date",
    "event": "event", "details": "event", "ends_on": "event",
    "with_imports": "list tag contact",
}  # fmt: skip


class AutomationForm(forms.ModelForm):
    details = forms.CharField(
        label="Details sent with it",
        max_length=400,
        required=False,
        help_text="Names separated by commas, such as course, price. Use them in your emails "
        "as {{course}}.",
    )

    class Meta:
        model = Automation
        fields = [
            "name", "sender", "trigger", "group", "tag", "field", "days_before", "at_hour",
            "event", "details", "ends_on", "with_imports",
        ]  # fmt: skip
        widgets = {
            **{n: forms.Select(attrs=PICK) for n in ("sender", "group", "tag", "field")},
            "trigger": forms.Select(attrs={**PICK, "data-trigger": ""}),
            "at_hour": forms.Select(
                attrs=PICK, choices=[(h, f"{h % 12 or 12}:00 {'am' if h < 12 else 'pm'}")
                                     for h in range(24)],
            ),
        }  # fmt: skip
        labels = {"group": "Which group", "tag": "Which tag"}
        help_texts = {
            "field": "A contact field of the type Date, such as Birthday.",
            "event": "Such as course_finished. Your website sends this name.",
            "ends_on": "Optional, such as course_bought.",
            "with_imports": "Off is safer: a large file would start it for everyone in it.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, rows in (
            ("sender", Sender.objects.all()),
            ("group", ContactList.objects.all()),
            ("tag", Tag.objects.all()),
            ("field", CustomField.objects.filter(kind="date", is_removed=False)),
        ):
            self.fields[name].queryset = rows
            self.fields[name].empty_label = "Choose"
        self.fields["days_before"].max_value = 60
        for name, kinds in SHOWS.items():
            self.fields[name].widget.attrs["data-when"] = kinds
        if self.instance.trigger == Trigger.EVENT:
            self.initial["details"] = ", ".join(self.instance.columns)

    def clean(self):
        data = super().clean()
        kind = data.get("trigger")
        needs = {Trigger.LIST: "group", Trigger.TAG: "tag", Trigger.DATE: "field",
                 Trigger.EVENT: "event"}  # fmt: skip
        if kind in needs and not data.get(needs[kind]) and needs[kind] not in self.errors:
            self.add_error(needs[kind], "This is needed.")
        if (data.get("days_before") or 0) > 60:
            self.add_error("days_before", "At most 60 days.")
        if kind == Trigger.CART:
            self.instance.columns, data["ends_on"] = CART_DETAILS, "order_placed"
        elif kind == Trigger.EVENT:
            names = [n.strip().lower().replace(" ", "_") for n in data["details"].split(",")]
            names = list(dict.fromkeys(n for n in names if n))
            if any(not n.isidentifier() or not n.isascii() for n in names):
                self.add_error("details", "Use letters, numbers and underscores only.")
            self.instance.columns = names[:20]
        else:
            self.instance.columns, data["ends_on"] = [], ""
        return data


class WaitForm(forms.Form):
    number = forms.IntegerField(label="How long", min_value=1, max_value=365)
    unit = forms.TypedChoiceField(
        label="Unit", coerce=int, choices=UNITS, widget=forms.Select(attrs=PICK)
    )

    def __init__(self, *args, step, **kwargs):
        super().__init__(*args, **kwargs)
        minutes = step.minutes or 1440
        for size, _ in UNITS:
            if minutes % size == 0:
                self.initial = {"number": minutes // size, "unit": size}
                break

    def apply(self, step):
        step.minutes = self.cleaned_data["number"] * self.cleaned_data["unit"]


class OnlyForm(forms.Form):
    test = forms.ChoiceField(
        label="Go on only if", choices=Step.Test, widget=forms.Select(attrs=PICK),
        help_text="Everyone else stops here.",
    )  # fmt: skip

    def __init__(self, *args, step, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial = {"test": step.test}

    def apply(self, step):
        step.test = self.cleaned_data["test"]


class TagForm(forms.Form):
    tag = forms.ModelChoiceField(
        None, label="Tag to add", empty_label="Choose", widget=forms.Select(attrs=PICK)
    )

    def __init__(self, *args, step, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tag"].queryset = Tag.objects.all()
        self.initial = {"tag": step.tag_id}

    def apply(self, step):
        step.tag = self.cleaned_data["tag"]


class EmailForm(forms.Form):
    start = forms.ChoiceField(
        label="Start from",
        widget=forms.Select(attrs=PICK),
        help_text="You get a copy to change. The original stays as it is.",
    )

    def __init__(self, *args, step, **kwargs):
        super().__init__(*args, **kwargs)
        mine = EmailTemplate.objects.filter(is_quick=False)[:200]
        self.fields["start"].choices = [
            ("Ready emails", [(k.value, k.label) for k in EmailKind]),
            ("Your templates", [(str(t.pk), t.name) for t in mine]),
        ]


STEP_FORMS = {"wait": WaitForm, "only": OnlyForm, "tag": TagForm, "email": EmailForm}
