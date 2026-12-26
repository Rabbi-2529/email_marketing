from django import forms
from django.contrib.auth import password_validation

from apps.accounts.models import User
from apps.billing.checkouts import on_sale
from apps.core.limits import plain_name


class SignupForm(forms.Form):
    company = forms.CharField(label="Company name", max_length=150, validators=[plain_name])
    name = forms.CharField(
        label="Your name",
        max_length=150,
        validators=[plain_name],
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
    )
    email = forms.EmailField(
        label="Your email",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        help_text="We send a link there to finish.",
    )
    package = forms.ModelChoiceField(
        None,
        label="Package",
        empty_label=None,
        widget=forms.Select(attrs={"class": "plain-select"}),
    )
    agree = forms.BooleanField(
        label="I only email people who agreed to it, and I follow the sending rules.",
        error_messages={"required": "You need to agree to this."},
    )
    # People never see this one. Programs that fill in everything do.
    website = forms.CharField(required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["package"].queryset = on_sale()

    def clean_email(self):
        return User.clean_email(self.cleaned_data["email"])

    @property
    def is_robot(self):
        return bool(self.data.get("website"))


class PasswordForm(forms.Form):
    password = forms.CharField(
        label="Choose a password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "autofocus": True}),
        help_text="At least 8 characters.",
    )

    def __init__(self, *args, person, **kwargs):
        super().__init__(*args, **kwargs)
        self.person = person

    def clean_password(self):
        password = self.cleaned_data["password"]
        user = User(email=self.person["email"], full_name=self.person["name"])
        password_validation.validate_password(password, user)
        return password
