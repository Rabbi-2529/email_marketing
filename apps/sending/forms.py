from ipaddress import ip_address

from django import forms

from apps.contacts.models import clean_email

from .models import Domain, Sender, SendingServer, SystemEmail, WatchedIP


class DomainForm(forms.Form):
    name = forms.CharField(
        label="Domain",
        max_length=253,
        help_text="The part after the @ in your email address, for example shop.com.",
    )


class SenderForm(forms.ModelForm):
    local = forms.RegexField(
        r"\A[A-Za-z0-9!#$%&'*+/=?^_{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_{|}~-]+)*\Z",
        label="Address before the @",
        max_length=64,
        help_text="For example hello or news.",
        error_messages={"invalid": "Use letters, numbers, dots and dashes."},
    )

    class Meta:
        model = Sender
        fields = ["name", "domain", "reply_to"]
        labels = {"name": "From name"}
        help_texts = {
            "name": "What people see in their inbox.",
            "reply_to": "Empty means the address above. Make sure someone reads it.",
        }
        widgets = {"domain": forms.Select(attrs={"data-select": ""})}

    field_order = ["name", "local", "domain", "reply_to"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["domain"].queryset = Domain.objects.all()
        self.fields["domain"].empty_label = None
        if self.instance.pk:
            self.fields["local"].initial = self.instance.email.partition("@")[0]

    def clean(self):
        data = super().clean()
        if data.get("local") and data.get("domain"):
            email = f"{data['local'].lower()}@{data['domain'].name}"
            if Sender.objects.filter(email=email).exclude(pk=self.instance.pk).exists():
                self.add_error("local", "You already have this address.")
            self.instance.email = email
        return data


class TestForm(forms.Form):
    to = forms.EmailField(label="Send a test to")

    def clean_to(self):
        return clean_email(self.cleaned_data["to"])


KEPT = "Saved. Type a new one to change it."
SMTP_FIELDS = ("host", "port", "security", "username", "password", "spf", "bounce_host")
SES_FIELDS = ("region", "access_key", "secret_key")


def check_security(form, data):
    local = (data.get("host") or "").strip() in ("localhost", "127.0.0.1", "::1")
    if data.get("security") == "none" and not local:
        form.add_error("security", "Without encryption, others could read the emails.")


class ServerForm(forms.ModelForm):
    """Secrets are never sent back to the browser. Left empty, the saved one stays."""

    SECRETS = ("password", "secret_key")

    class Meta:
        model = SendingServer
        fields = [
            "name", *SMTP_FIELDS, *SES_FIELDS, "per_hour", "warm_up", "is_active", "is_default",
        ]  # fmt: skip
        widgets = {
            "security": forms.Select(attrs={"data-select": ""}),
            "password": forms.PasswordInput(attrs={"autocomplete": "new-password"}),
            "secret_key": forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        }

    def __init__(self, *args, kind, in_use=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = self.instance.kind = kind
        self.required = ("host", "port") if kind == "smtp" else SES_FIELDS
        for name in SES_FIELDS if kind == "smtp" else SMTP_FIELDS:
            del self.fields[name]
        self.saved = {n: getattr(self.instance, n) for n in self.SECRETS if n in self.fields}
        for name, value in self.saved.items():
            self.initial.pop(name, None)
            self.fields[name].help_text = KEPT if value else ""
        if in_use and kind == "ses":
            self.fields["region"].disabled = True
            self.fields["region"].help_text = "Domains are set up here, so it cannot change."

    def _get_validation_exclusions(self):
        # The view hands the default over from the old server, so two is not an error here.
        return super()._get_validation_exclusions() | {"is_default"}

    def clean(self):
        data = super().clean()
        for name, value in self.saved.items():
            data[name] = data.get(name) or value
        for name in self.required:
            if not data.get(name) and name not in self.errors:
                self.add_error(name, "This field is required.")
        if self.kind == "smtp":
            check_security(self, data)
        if data.get("is_default") and not data.get("is_active"):
            self.add_error("is_active", "The server for new domains must be in use.")
        return data


class ReturnsForm(forms.ModelForm):
    """How bounces and spam reports come back from a server."""

    SMTP = ("bounce_address", "inbox_host", "inbox_port", "inbox_username", "inbox_password")
    SES = ("configuration_set", "topic")

    class Meta:
        model = SendingServer
        fields = [
            "bounce_address", "inbox_host", "inbox_port", "inbox_username", "inbox_password",
            "configuration_set", "topic",
        ]  # fmt: skip
        widgets = {"inbox_password": forms.PasswordInput(attrs={"autocomplete": "new-password"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        is_ses = self.instance.kind == SendingServer.Kind.SES
        for name in self.SMTP if is_ses else self.SES:
            del self.fields[name]
        self.saved = "" if is_ses else self.instance.inbox_password
        if not is_ses:
            self.initial.pop("inbox_password", None)
            self.fields["inbox_password"].help_text = KEPT if self.saved else ""
            self.fields["inbox_host"].help_text = "Empty switches the reading off."

    def clean(self):
        data = super().clean()
        if "inbox_host" in self.fields:
            data["inbox_password"] = data.get("inbox_password") or self.saved
            if data.get("inbox_host"):
                for name in ("bounce_address", "inbox_username", "inbox_password"):
                    if not data.get(name) and name not in self.errors:
                        self.add_error(name, "This field is required.")
        elif bool(data.get("topic")) != bool(data.get("configuration_set")):
            self.add_error("topic", "Fill in both, or neither.")
        return data


class ServerTestForm(TestForm):
    from_email = forms.EmailField(
        label="From address", help_text="One this mail service allows you to send from."
    )
    field_order = ["from_email", "to"]


class MailboxForm(forms.ModelForm):
    """The mailbox for forgotten passwords, filled in ready for ours: only the password is left."""

    FIRST = {
        "from_email": "support@iglweb.com",
        "host": "mail.iglweb.com",
        "port": 465,
        "security": "tls",
        "username": "support@iglweb.com",
    }
    to = forms.EmailField(label="Send a test to", help_text="It is saved once this test works.")

    class Meta:
        model = SystemEmail
        fields = [
            "from_email", "host", "port", "security", "username", "password",
            "invitations", "sign_ups",
        ]  # fmt: skip
        widgets = {
            "security": forms.Select(attrs={"data-select": ""}),
            "password": forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        }

    def __init__(self, *args, instance=None, initial=None, **kwargs):
        first = {} if instance else self.FIRST
        super().__init__(*args, instance=instance, initial={**first, **initial}, **kwargs)
        self.saved = self.instance.password
        self.initial.pop("password", None)
        self.fields["password"].help_text = KEPT if self.saved else ""

    def clean(self):
        data = super().clean()
        data["password"] = data.get("password") or self.saved
        if data.get("username") and not data["password"] and "password" not in self.errors:
            self.add_error("password", "This field is required.")
        check_security(self, data)
        return data


class WatchedIPForm(forms.ModelForm):
    class Meta:
        model = WatchedIP
        fields = ["ip", "note"]

    def clean_ip(self):
        ip = self.cleaned_data["ip"]
        if not ip_address(ip).is_global:
            raise forms.ValidationError("This address is not on the internet.")
        return ip
