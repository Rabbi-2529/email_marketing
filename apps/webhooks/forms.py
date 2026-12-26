from django import forms

from .models import Webhook
from .post import BadAddress, check

MOST = 10


class WebhookForm(forms.ModelForm):
    events = forms.MultipleChoiceField(
        label="Tell it when an email is",
        choices=Webhook.Kind.choices,
        widget=forms.SelectMultiple(attrs={"data-select": "", "data-placeholder": "Choose"}),
        help_text="Opened and clicked are only counted for campaigns.",
    )

    class Meta:
        model = Webhook
        fields = ["url", "events", "is_active"]
        widgets = {"url": forms.TextInput(attrs={"placeholder": "https://", "inputmode": "url"})}
        help_texts = {"url": "Where we send events. It must start with https://."}

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        try:
            check(url)
        except BadAddress as error:
            raise forms.ValidationError(str(error)) from None
        return url

    def save(self, commit=True):
        """Saving also gives a webhook that failed a fresh start."""
        self.instance.fails, self.instance.problem = 0, ""
        self.instance.failing_since = self.instance.next_at = None
        return super().save(commit)
