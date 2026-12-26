import re

from django import forms

from .models import Payment

M = Payment.Method


class PayForm(forms.Form):
    way = forms.ChoiceField(label="How would you like to pay?", widget=forms.RadioSelect)
    phone = forms.CharField(label="Your phone number", max_length=20, required=False)
    method = forms.ChoiceField(
        label="Paid with",
        required=False,
        choices=[("", "Choose"), (M.BKASH, "bKash"), (M.NAGAD, "Nagad"), (M.BANK, "Bank transfer"),
                 (M.OTHER, "Other")],
        widget=forms.Select(attrs={"data-select": ""}),
    )  # fmt: skip
    reference = forms.CharField(label="Transaction number", max_length=80, required=False)

    def __init__(self, *args, setup, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["way"].choices = [
            *([("online", "Card, bKash, Nagad or bank, online")] if setup.is_online else []),
            *([("manual", "Send the money yourself")] if setup.manual else []),
        ]
        self.initial["way"] = next((value for value, _ in self.fields["way"].choices), "")

    def clean(self):
        data = super().clean()
        if data.get("way") == "online":
            phone = re.sub(r"[ -]", "", data.get("phone", ""))
            if not re.fullmatch(r"\+?[0-9]{8,15}", phone):
                self.add_error("phone", "Enter your phone number. The payment page needs it.")
            data["phone"] = phone
        elif data.get("way") == "manual":
            if not data.get("method"):
                self.add_error("method", "Choose how you paid.")
            if len(data.get("reference", "")) < 4:
                self.add_error("reference", "Enter the transaction number of your payment.")
        return data
