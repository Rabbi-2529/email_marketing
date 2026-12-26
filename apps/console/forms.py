from datetime import timedelta

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone
from django.utils.text import slugify

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.billing.models import FEATURES, LIMITS, Package, Payment, PaymentSetup
from apps.companies.models import Company


def date_input():
    return forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def select():
    return forms.Select(attrs={"data-select": ""})


def password_field(help_text):
    widget = forms.PasswordInput(attrs={"autocomplete": "new-password", "data-show": ""})
    return forms.CharField(
        label="Password", required=False, strip=False, widget=widget, help_text=help_text
    )


def packages_on_sale():
    return Package.objects.exclude(status=Package.Status.RETIRED)


class PackageForm(forms.ModelForm):
    class Meta:
        model = Package
        fields = [
            "name", "description", "price", "months", "status", "position", *LIMITS, *FEATURES,
        ]  # fmt: skip
        widgets = {"status": select()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in LIMITS:
            self.fields[name].widget.attrs["placeholder"] = "Unlimited"

    @property
    def main_fields(self):
        return [self[name] for name in ("name", "description")]

    @property
    def price_fields(self):
        return [self[name] for name in ("price", "months", "status", "position")]

    @property
    def limit_fields(self):
        return [self[name] for name in LIMITS]

    @property
    def feature_fields(self):
        return [self[name] for name in FEATURES]


class CompanyForm(forms.ModelForm):
    owner_name = forms.CharField(max_length=150)
    owner_email = forms.EmailField(help_text="They sign in with this.")
    password = password_field(
        "At least 8 characters. Give it to the owner yourself. Empty means they get an "
        "invitation to choose their own."
    )
    package = forms.ModelChoiceField(None, widget=select(), empty_label="Choose a package")
    is_trial = forms.BooleanField(label="This is a free trial", required=False, initial=True)
    ends_on = forms.DateField(
        label="Runs until",
        required=False,
        widget=date_input(),
        help_text="Empty means it never ends. Recording a payment extends it.",
    )

    class Meta:
        model = Company
        fields = ["name"]
        labels = {"name": "Company name"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = packages_on_sale()
        self.fields["ends_on"].initial = timezone.localdate() + timedelta(days=13)

    def clean_owner_email(self):
        email = User.clean_email(self.cleaned_data["owner_email"])
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("This email already has an account.")
        return email

    def clean_ends_on(self):
        return not_past(self.cleaned_data["ends_on"])

    def clean(self):
        data = super().clean()
        person = User(email=data.get("owner_email", ""), full_name=data.get("owner_name", ""))
        check_password(self, person)
        return data


def check_password(form, person):
    try:
        if form.cleaned_data.get("password"):
            validate_password(form.cleaned_data["password"], person)
    except forms.ValidationError as error:
        form.add_error("password", error)


def not_past(day):
    if day and day < timezone.localdate():
        raise forms.ValidationError("Choose today or a later date.")
    return day


def free_slug(name):
    """A short unique name for addresses. Bangla-only names fall back to `company`."""
    base = slugify(name)[:50] or "company"
    slug, number = base, 1
    while Company.objects.filter(slug=slug).exists():
        number += 1
        slug = f"{base}-{number}"
    return slug


class CompanyEditForm(forms.ModelForm):
    person = forms.ModelChoiceField(
        None, label="Set a password for", widget=select(), empty_label=None, required=False
    )
    password = password_field(
        "At least 8 characters. It replaces the old one and signs them out everywhere. Empty "
        "changes nothing."
    )

    class Meta:
        model = Company
        fields = ["name"]
        labels = {"name": "Company name"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        team = User.objects.filter(company=self.instance, is_active=True)
        self.fields["person"].queryset = team.order_by("email")
        self.fields["person"].label_from_instance = lambda user: (
            f"{user.email} ({user.get_role_display()})"
        )
        self.initial["person"] = team.filter(role=Role.OWNER).order_by("pk").first()

    def clean(self):
        data = super().clean()
        if data.get("password") and not data.get("person"):
            if "person" not in self.errors:
                self.add_error("person", "Choose who gets this password.")
        else:
            check_password(self, data.get("person"))
        return data


class GivePackageForm(forms.Form):
    package = forms.ModelChoiceField(None, widget=select(), empty_label="Choose a package")
    is_trial = forms.BooleanField(label="This is a free trial", required=False)
    ends_on = forms.DateField(
        label="Runs until",
        required=False,
        widget=date_input(),
        help_text="Empty means it never ends.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = packages_on_sale()

    def clean_ends_on(self):
        return not_past(self.cleaned_data["ends_on"])


class ChangePackageForm(forms.Form):
    package = forms.ModelChoiceField(
        None,
        widget=select(),
        empty_label=None,
        help_text="The new limits apply at once. The end date stays the same.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = packages_on_sale()


class DatesForm(forms.Form):
    ends_on = forms.DateField(
        label="Runs until",
        required=False,
        widget=date_input(),
        help_text="Empty means it never ends. A past date ends it now.",
    )
    is_trial = forms.BooleanField(label="This is a free trial", required=False)


class PaymentForm(forms.ModelForm):
    months = forms.IntegerField(min_value=1, max_value=60, label="Months paid for")

    class Meta:
        model = Payment
        fields = ["amount", "months", "method", "reference", "paid_on", "note"]
        widgets = {"method": select(), "paid_on": date_input()}
        labels = {"reference": "Transaction number", "paid_on": "Received on"}
        help_texts = {"reference": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["method"].choices = [("", "Choose a method"), *Payment.Method.choices]

    def clean_paid_on(self):
        day = self.cleaned_data["paid_on"]
        if day > timezone.localdate():
            raise forms.ValidationError("This date is in the future.")
        return day


class ReasonForm(forms.Form):
    reason = forms.CharField(max_length=200)


class OverridesForm(forms.Form):
    """One row per limit: empty follows the package."""

    def __init__(self, *args, access, **kwargs):
        super().__init__(*args, **kwargs)
        package = access.subscription
        for key, label in LIMITS.items():
            normal = getattr(package, key)
            self.fields[key] = forms.CharField(
                label=label,
                required=False,
                help_text=f"Package: {'unlimited' if normal is None else f'{normal:,}'}",
                widget=forms.TextInput(attrs={"placeholder": "Same as the package"}),
            )
            if key in access.overrides:
                value = access.overrides[key]
                self.fields[key].initial = "unlimited" if value is None else value
        for key, label in FEATURES.items():
            normal = "on" if getattr(package, key) else "off"
            self.fields[key] = forms.ChoiceField(
                label=label,
                required=False,
                choices=[("", f"Same as the package ({normal})"), ("1", "On"), ("0", "Off")],
                widget=select(),
                initial=str(access.overrides[key]) if key in access.overrides else "",
            )

    def clean(self):
        data = super().clean()
        self.values = {}
        for key in LIMITS:
            text = (data.get(key) or "").strip().lower().replace(",", "")
            if text == "unlimited":
                self.values[key] = None
            elif text.isascii() and text.isdigit() and int(text) <= 2_000_000_000:
                self.values[key] = int(text)
            elif text:
                self.add_error(key, "Enter a number, or the word unlimited.")
        for key in FEATURES:
            if data.get(key):
                self.values[key] = int(data[key])
        return data


class PaymentSetupForm(forms.ModelForm):
    password = forms.CharField(
        label="Store password",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text="Leave empty to keep the saved one. It is stored encrypted.",
    )

    class Meta:
        model = PaymentSetup
        fields = ["store_id", "is_test", "manual"]
        widgets = {"manual": forms.Textarea(attrs={"rows": 5})}

    field_order = ["store_id", "password", "is_test", "manual"]

    def clean(self):
        data = super().clean()
        if data.get("store_id") and not (data.get("password") or self.instance.store_password):
            self.add_error("password", "Enter the store password too.")
        return data

    def save(self, commit=True):
        if self.cleaned_data["password"]:
            self.instance.store_password = self.cleaned_data["password"]
        return super().save(commit)
