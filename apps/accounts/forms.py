from django import forms
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm

from apps.core.limits import plain_name

from .models import User
from .permissions import Role
from .services import login_is_blocked, record_login


class LoginForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "That email and password do not match.",
        "blocked": "Too many failed tries. Wait 15 minutes and try again.",
        "company_inactive": "Your company's account is not active. Please contact support.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget = forms.EmailInput(
            attrs={"autofocus": True, "autocomplete": "username"}
        )

    def clean(self):
        email = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if not email or not password:
            return self.cleaned_data
        if login_is_blocked(self.request, email):
            raise forms.ValidationError(self.error_messages["blocked"], code="blocked")
        try:
            cleaned = super().clean()
        except forms.ValidationError as error:
            if getattr(error, "code", "") != "company_inactive":
                record_login(self.request, email, success=False)
            raise
        record_login(self.request, email, success=True)
        return cleaned

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_root and not user.company.is_active:
            raise forms.ValidationError(
                self.error_messages["company_inactive"], code="company_inactive"
            )


class NamedForm(forms.ModelForm):
    def clean_full_name(self):
        plain_name(self.cleaned_data["full_name"])
        return self.cleaned_data["full_name"]


class InviteForm(NamedForm):
    role = forms.ChoiceField(
        choices=Role.choices, initial=Role.EDITOR, widget=forms.Select(attrs={"data-select": ""})
    )

    class Meta:
        model = User
        fields = ["full_name", "email", "role"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["full_name"].required = True

    def clean_email(self):
        email = User.clean_email(self.cleaned_data["email"])
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("This email already has an account.")
        return email


class MemberForm(NamedForm):
    role = forms.ChoiceField(choices=Role.choices, widget=forms.Select(attrs={"data-select": ""}))

    class Meta:
        model = User
        fields = ["full_name", "role", "is_active"]
        labels = {"is_active": "Can sign in"}


class ProfileForm(NamedForm):
    class Meta:
        model = User
        fields = ["full_name", "theme"]
        widgets = {"theme": forms.Select(attrs={"data-select": ""})}


class ResetForm(PasswordResetForm):
    def get_users(self, email):
        """Also people who were invited and have no password yet: the link is the same, and
        their invitation may never have arrived."""
        return User.objects.filter(email=User.clean_email(email), is_active=True)
