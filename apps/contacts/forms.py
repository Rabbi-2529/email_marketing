from django import forms

from .models import Contact, ContactList, CustomField, ImportJob, Segment, Tag
from .models import clean_email as tidy
from .services import active_fields
from .values import parse_value

MANY = {"data-select": "", "data-placeholder": "None"}


class OncePerCompany:
    """Django cannot check this itself, because the company is not part of the form."""

    once = "name"

    def clean(self):
        data = super().clean()
        value = data.get(self.once)
        if value:
            same = self.others().filter(**{f"{self.once}__iexact": value})
            if same.exclude(pk=self.instance.pk).exists():
                self.add_error(self.once, self.once_message)
        return data

    once_message = "You already have one with this name."

    def others(self):
        return self._meta.model.objects.all()


class ContactForm(OncePerCompany, forms.ModelForm):
    once = "email"
    once_message = "You already have a contact with this email."

    lists = forms.ModelMultipleChoiceField(
        None, required=False, widget=forms.SelectMultiple(attrs=MANY)
    )
    tags = forms.ModelMultipleChoiceField(
        None, required=False, widget=forms.SelectMultiple(attrs=MANY)
    )

    class Meta:
        model = Contact
        fields = ["email", "first_name", "last_name", "phone"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lists"].queryset = ContactList.objects.all()
        self.fields["tags"].queryset = Tag.objects.all()
        if self.instance.pk:
            for name, related in (("lists", "memberships"), ("tags", "taggings")):
                rows = getattr(self.instance, related)
                self.fields[name].initial = list(rows.values_list("group_id", flat=True))
        self.extra = list(active_fields())
        for field in self.extra:
            widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
            self.fields[f"data_{field.key}"] = forms.CharField(
                label=field.label,
                required=False,
                max_length=500,
                widget=widgets.get(field.kind, forms.TextInput()),
                initial=self.instance.data.get(field.key, ""),
            )
        self.order_fields([*self.Meta.fields, *(f"data_{f.key}" for f in self.extra)])

    def clean_email(self):
        return tidy(self.cleaned_data["email"])

    def clean(self):
        data = super().clean()
        stored = dict(self.instance.data)
        for field in self.extra:
            name = f"data_{field.key}"
            if name not in data:
                continue
            try:
                value = parse_value(field.kind, data[name])
            except ValueError as error:
                self.add_error(name, f"This {error}.")
                continue
            stored.pop(field.key, None)
            if value is not None:
                stored[field.key] = value
        self.instance.data = stored
        return data


class ListForm(OncePerCompany, forms.ModelForm):
    class Meta:
        model = ContactList
        fields = ["name", "description"]


class TagForm(OncePerCompany, forms.ModelForm):
    class Meta:
        model = Tag
        fields = ["name"]


class FieldForm(OncePerCompany, forms.ModelForm):
    once = "label"

    class Meta:
        model = CustomField
        fields = ["label", "kind"]
        widgets = {"kind": forms.Select(attrs={"data-select": ""})}
        help_texts = {"label": "For example Birthday or City."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:  # saved values are of this type, so it cannot change
            del self.fields["kind"]

    def others(self):
        return active_fields()


class SegmentForm(OncePerCompany, forms.ModelForm):
    rules = forms.JSONField(widget=forms.HiddenInput)

    class Meta:
        model = Segment
        fields = ["name", "match_all", "rules"]


class BlockForm(forms.Form):
    emails = forms.CharField(
        label="Email addresses",
        widget=forms.Textarea(attrs={"rows": 5}),
        max_length=50_000,
        help_text="One per line, or separated by commas.",
    )
    note = forms.CharField(max_length=200, required=False, help_text="Why, for your own records.")

    def clean_emails(self):
        text = self.cleaned_data["emails"].replace(",", " ").replace(";", " ")
        emails = [tidy(word) for word in text.split()]
        check = forms.EmailField()
        for email in emails:
            try:
                check.clean(email)
            except forms.ValidationError:
                raise forms.ValidationError(f"{email[:80]} is not an email address.") from None
        return emails


CONSENT = (
    "Everyone in this file agreed to receive emails from us. "
    "It is not a bought, rented or collected list."
)


class ImportForm(forms.ModelForm):
    file = forms.FileField(
        label="CSV or Excel file",
        widget=forms.FileInput(attrs={"accept": ".csv,.txt,.xlsx"}),
        help_text="The first row must hold the column names. Up to 30 MB.",
    )
    lists = forms.ModelMultipleChoiceField(
        None, label="Add everyone to", required=False, widget=forms.SelectMultiple(attrs=MANY)
    )
    new_list = forms.CharField(label="Or make a new group", max_length=80, required=False)
    agree = forms.BooleanField(
        label=CONSENT, error_messages={"required": "You can only import people who agreed."}
    )

    class Meta:
        model = ImportJob
        fields = ["tag_name", "update_existing"]
        labels = {
            "tag_name": "Tag everyone with",
            "update_existing": "Update people I already have",
        }

    field_order = ["file", "lists", "new_list", "tag_name", "update_existing", "agree"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lists"].queryset = ContactList.objects.all()

    def clean_tag_name(self):
        name = self.cleaned_data["tag_name"].strip()
        same = Tag.objects.filter(name__iexact=name).first()
        return same.name if same else name
