from django import forms

from .models import SCOPES, ApiKey, RootKey


class KeyForm(forms.ModelForm):
    scopes = forms.MultipleChoiceField(
        label="What it may do",
        choices=SCOPES.items(),
        widget=forms.SelectMultiple(attrs={"data-select": "", "data-placeholder": "Choose"}),
        help_text="Give only what the program needs. This cannot be changed later.",
        initial=["messages.send"],
    )

    class Meta:
        model = ApiKey
        fields = ["name", "scopes"]


class RootKeyForm(forms.ModelForm):
    class Meta:
        model = RootKey
        fields = ["name"]
