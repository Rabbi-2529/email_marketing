from datetime import timedelta

from django import forms
from django.db.models import Count
from django.utils import timezone
from django.utils.html import strip_tags

from apps.accounts.models import User
from apps.contacts.models import Contact, ContactList, Segment
from apps.sending.models import Sender
from apps.templates_lib.blocks import clean_link, clean_text
from apps.templates_lib.models import EmailTemplate

from . import compose
from .forms import add_test_fields, clean_test

# value: (label, icon)
WAYS = {
    "typed": ("Send Email", "mail"),
    "file": ("Upload File", "upload"),
    "group": ("Group Contact", "users"),
    "dynamic": ("Dynamic Email", "fields"),
    "employee": ("Employee", "team"),
}
OWN_PEOPLE = ("typed", "file", "dynamic")


class ComposeForm(forms.Form):
    way = forms.ChoiceField(choices=[(way, label) for way, (label, _) in WAYS.items()])
    sender = forms.ModelChoiceField(
        None,
        label="Sender email",
        empty_label="Choose",
        widget=forms.Select(attrs={"data-select": ""}),
        help_text="The address people see this email come from.",
    )
    emails = forms.CharField(
        label="Email addresses",
        required=False,
        widget=forms.Textarea(
            attrs={
                "rows": 6,
                "placeholder": "nadia@example.com\nrahim@example.com\nKarim <karim@example.com>",
                "spellcheck": "false",
            }
        ),
    )
    file = forms.FileField(
        label="Select file (xlsx, csv, txt)",
        required=False,
        widget=forms.FileInput(attrs={"accept": ".csv,.txt,.xlsx"}),
    )
    column = forms.IntegerField(required=False, widget=forms.HiddenInput)
    groups = forms.MultipleChoiceField(
        label="Select contact group",
        required=False,
        widget=forms.SelectMultiple(attrs={"data-select": "", "data-placeholder": "Choose"}),
    )
    staff = forms.ModelMultipleChoiceField(
        None,
        label="Select employees",
        required=False,
        widget=forms.SelectMultiple(attrs={"data-select": "", "data-placeholder": "Choose"}),
        help_text="The people on your team in this panel.",
    )
    look = forms.ChoiceField(
        choices=[("designed", "With logo and colours"), ("plain", "Plain text")],
        initial="designed",
    )
    template = forms.ModelChoiceField(None, required=False, widget=forms.HiddenInput)
    subject = forms.CharField(max_length=200)
    content = forms.CharField(required=False, widget=forms.HiddenInput)
    button = forms.CharField(label="Button text", max_length=60, required=False)
    link = forms.CharField(
        label="Button link",
        max_length=2000,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "https://", "inputmode": "url"}),
    )
    address = forms.CharField(
        label="Your postal address",
        max_length=300,
        required=False,
        help_text="Shown small at the end. We remember it for next time.",
    )
    when = forms.ChoiceField(choices=[("now", "Send now"), ("later", "Send later")], initial="now")
    send_at = forms.DateTimeField(
        label="Send at",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    name = forms.CharField(
        label="Campaign title",
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Only you see this"}),
    )
    agree = forms.BooleanField(
        label="These people agreed to get emails from us. It is not a bought or collected list.",
        required=False,
    )

    def __init__(self, *args, earlier=None, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        add_test_fields(self, company)
        self.earlier = earlier  # the campaign whose people get it again
        self.fields["sender"].queryset = Sender.objects.select_related("domain__server")
        self.fields["staff"].queryset = User.members.filter(is_active=True)
        self.fields["template"].queryset = EmailTemplate.objects.all()
        lists = ContactList.objects.annotate(count=Count("members"))
        self.fields["groups"].choices = [
            ("everyone", f"Everyone ({Contact.objects.count():,})"),
            ("Groups", [(f"list:{g.pk}", f"{g.name} ({g.count:,})") for g in lists]),
            ("Segments", [(f"segment:{s.pk}", s.name) for s in Segment.objects.all()]),
        ]

    def clean_link(self):
        link = self.cleaned_data["link"].strip()
        found = clean_link(link)
        if link and not found:
            raise forms.ValidationError("Enter a web address, such as https://example.com.")
        return found

    def clean_content(self):
        return clean_text(self.cleaned_data["content"])

    @property
    def testing(self):
        """A preview or a test needs the email, but not the people."""
        return bool(self.data.get("only"))

    def clean(self):
        data = super().clean()
        if not data.get("template"):
            if not forms.CharField(required=False).clean(_words(data.get("content"))):
                self.add_error("content", "Write your email, or use a template.")
            if data.get("button") and not data.get("link") and "link" not in self.errors:
                self.add_error("link", "Where should the button go?")
            if not data.get("address"):
                self.add_error("address", "Enter your postal address. Inboxes expect one.")
        if not self.testing:
            self._people(data)
            clean_test(self, data)
            if data.get("when") == "later":
                if not data.get("send_at"):
                    if "send_at" not in self.errors:
                        self.add_error("send_at", "Choose a day and time.")
                elif data["send_at"] <= timezone.now() + timedelta(seconds=30):
                    self.add_error("send_at", "Choose a time in the future.")
            else:
                data["send_at"] = None
        return data

    def _people(self, data):
        way, people = data.get("way"), None
        try:
            if way == "typed":
                if self.earlier:
                    people = compose.same_people(self.earlier)
                    more = compose.typed(data.get("emails", ""))
                    people.found = more.found | people.found
                    people.wrong = more.wrong
                else:
                    people = compose.typed(data.get("emails", ""))
                if people.wrong:
                    shown = ", ".join(people.wrong[:5])
                    self.add_error("emails", f"Not an email address: {shown}")
                elif not people.found:
                    self.add_error("emails", "Enter at least one address.")
            elif way in ("file", "dynamic"):
                if not data.get("file"):
                    if "file" not in self.errors:
                        self.add_error("file", "Choose a file.")
                elif data.get("column") is None:
                    self.add_error("file", "Choose which column holds the email address.")
                else:
                    people = compose.from_file(data["file"], data["column"])
                    if not people.found:
                        self.add_error("file", "That column has no email addresses.")
            elif way == "group" and not data.get("groups"):
                self.add_error("groups", "Choose a group.")
            elif way == "employee":
                people = compose.People()
                for user in data.get("staff") or []:
                    first, _, last = str(user.full_name).partition(" ")
                    people.add(user.email, {"first_name": first, "last_name": last})
                if not people.found:
                    self.add_error("staff", "Choose at least one person.")
        except compose.FileProblem as problem:
            self.add_error("emails" if way == "typed" else "file", str(problem))
        if way in OWN_PEOPLE and not self.earlier and not data.get("agree"):
            self.add_error("agree", "You can only email people who agreed.")
        data["people"] = people

    def audience(self):
        """(everyone, {"lists": [...], "segments": [...]}) for the Group Contact tab."""
        chosen = self.cleaned_data["groups"]
        found = {"lists": [], "segments": []}
        for one in chosen:
            kind, _, pk = one.partition(":")
            if pk:
                found[f"{kind}s"].append(int(pk))
        everyone = "everyone" in chosen
        return everyone, {} if everyone else found


def _words(html):
    return strip_tags(html or "").replace("&nbsp;", " ").strip()
