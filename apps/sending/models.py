from datetime import timedelta

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.core.fields import EncryptedTextField
from apps.core.models import CompanyOwnedModel, TimeStampedModel

one_line = RegexValidator(r"\A[^\x00-\x1f\x7f]*\Z", "Use one line of plain text.")


class SendingServer(TimeStampedModel):
    """A mail service that root has set up. Every company sends through one of these."""

    class Kind(models.TextChoices):
        SES = "ses", "Amazon SES"
        SMTP = "smtp", "SMTP server"

    class Security(models.TextChoices):
        STARTTLS = "starttls", "STARTTLS (port 587)"
        TLS = "tls", "TLS (port 465)"
        NONE = "none", "None (only for a server on this computer)"

    name = models.CharField(max_length=60, unique=True)
    kind = models.CharField("Type", max_length=10, choices=Kind)
    is_active = models.BooleanField("In use", default=True)
    is_default = models.BooleanField("Use for new domains", default=False)

    host = models.CharField(max_length=200, blank=True)
    port = models.PositiveIntegerField(null=True, blank=True)
    security = models.CharField(max_length=10, choices=Security, default=Security.STARTTLS)
    username = models.CharField(max_length=200, blank=True)
    password = EncryptedTextField(blank=True)
    spf = models.CharField(
        "SPF part",
        max_length=150,
        blank=True,
        help_text="What companies add to their DNS to allow this server, for example "
        "include:spf.example.com or ip4:203.0.113.5. Your mail service tells you this.",
    )
    bounce_host = models.CharField(
        "Bounce mail server",
        max_length=200,
        blank=True,
        help_text="The server that receives returned emails, for example mail.example.com.",
    )

    per_hour = models.PositiveIntegerField(
        "Most emails per hour",
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Shared by every company on this server. Ask your provider for its limit. "
        "Empty means no limit.",
    )
    warm_up = models.BooleanField(
        "Warm up new domains",
        default=True,
        help_text="A new domain starts with 500 campaign emails a day and grows each day, so "
        "inboxes learn to trust it.",
    )
    next_at = models.DateTimeField(null=True, editable=False)  # when it may send again

    # Where returned emails come back to, and how we read them.
    bounce_address = models.EmailField(
        "Returned emails go to",
        blank=True,
        help_text="A mailbox used for nothing else, for example bounces@example.com.",
    )
    inbox_host = models.CharField("IMAP server", max_length=200, blank=True)
    inbox_port = models.PositiveIntegerField("IMAP port", default=993)
    inbox_username = models.CharField("Username", max_length=200, blank=True)
    inbox_password = EncryptedTextField("Password", blank=True)
    inbox_mark = models.CharField(max_length=40, blank=True, editable=False)  # read up to here
    inbox_read_at = models.DateTimeField(null=True, editable=False)
    inbox_problem = models.CharField(max_length=300, blank=True, editable=False)
    configuration_set = models.CharField(max_length=64, blank=True)
    topic = models.CharField(
        "SNS topic ARN",
        max_length=256,
        blank=True,
        help_text="For example arn:aws:sns:ap-south-1:123456789012:email-events.",
    )

    region = models.CharField(max_length=30, blank=True, help_text="For example ap-south-1.")
    access_key = models.CharField(max_length=128, blank=True)
    secret_key = EncryptedTextField(blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_default"], condition=Q(is_default=True), name="one_default_server"
            )
        ]

    def __str__(self):
        return self.name

    @property
    def spf_part(self):
        return "include:amazonses.com" if self.kind == self.Kind.SES else self.spf

    @property
    def return_host(self):
        if self.kind == self.Kind.SES:
            return f"feedback-smtp.{self.region}.amazonses.com"
        return self.bounce_host


class Domain(CompanyOwnedModel):
    """A domain the company sends from. Each has its own signing key, so publishing that
    key in DNS also proves the company controls the domain."""

    GRACE = timedelta(days=3)  # sending goes on this long after a record disappears

    name = models.CharField(max_length=253)
    server = models.ForeignKey(SendingServer, on_delete=models.PROTECT, related_name="+")
    selector = models.CharField(max_length=40)
    private_key = EncryptedTextField()
    public_key = models.TextField()
    # Set once our key is seen in its DNS. From then on no other company can claim it.
    is_claimed = models.BooleanField(default=False)
    checks = models.JSONField(default=dict)
    checked_at = models.DateTimeField(null=True)
    verified_at = models.DateTimeField(null=True)
    failing_since = models.DateTimeField(null=True)
    problem = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="domain_once_per_company"),
            models.UniqueConstraint(
                fields=["name"], condition=Q(is_claimed=True), name="domain_claimed_once"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def return_domain(self):
        """Returned emails come here. It is also what SPF is checked against."""
        return f"bounce.{self.name}"

    @property
    def is_ready(self):
        if self.verified_at is None or not self.server.is_active:
            return False
        return self.failing_since is None or timezone.now() - self.failing_since < self.GRACE

    @property
    def state(self):
        """(label, tone) for a badge."""
        if self.is_ready:
            return ("Needs attention", "warn") if self.failing_since else ("Ready", "ok")
        return ("Not working", "bad") if self.verified_at else ("Waiting for DNS", "info")


class Hold(CompanyOwnedModel):
    """All sending of a company is stopped, because too many emails bounced or were marked as
    spam. Only root can lift it. One bad sender would otherwise hurt everyone on the server."""

    reason = models.CharField(max_length=300)
    lifted_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["company"], condition=Q(lifted_at=None), name="one_open_hold"
            )
        ]

    def __str__(self):
        return self.reason


class DailyEmails(CompanyOwnedModel):
    """How many campaign emails a domain sent in a day. Decides how far it is warmed up."""

    domain = models.ForeignKey(Domain, on_delete=models.CASCADE, related_name="+")
    day = models.DateField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["domain", "day"], name="one_count_per_day")]

    def __str__(self):
        return f"{self.domain_id} on {self.day}: {self.count}"


class Sender(CompanyOwnedModel):
    """A From name and address."""

    name = models.CharField(max_length=80, validators=[one_line])
    email = models.EmailField()
    domain = models.ForeignKey(Domain, on_delete=models.CASCADE, related_name="senders")
    reply_to = models.EmailField("Replies go to", blank=True)

    class Meta:
        ordering = ["email"]
        constraints = [
            models.UniqueConstraint(fields=["company", "email"], name="sender_once_per_company")
        ]

    def __str__(self):
        return f"{self.name} <{self.email}>"


class Message(CompanyOwnedModel):
    """One email sent by itself: a test, or an order email through the API."""

    class Kind(models.TextChoices):
        TEST = "test", "Test"
        API = "api", "API"

    class Status(models.TextChoices):
        QUEUED = "queued", "Waiting"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        UNSURE = "unsure", "Not sure"  # may have arrived, so it is not sent again

    TONES = {Status.SENT: "ok", Status.FAILED: "bad", Status.UNSURE: "warn"}

    kind = models.CharField(max_length=10, choices=Kind)
    sender = models.ForeignKey(Sender, on_delete=models.SET_NULL, null=True, related_name="+")
    from_email = models.EmailField()
    to = models.EmailField()
    subject = models.CharField(max_length=250)
    status = models.CharField(max_length=10, choices=Status, default=Status.SENDING)
    provider_id = models.CharField(max_length=200, blank=True)
    error = models.CharField(max_length=300, blank=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    # The rest is only for emails through the API.
    uid = models.CharField(max_length=20, null=True, unique=True)  # noqa: DJ001 (tests have none)
    reference = models.CharField(max_length=100, blank=True)  # the company's own number for it
    reply_to = models.EmailField(blank=True)
    html = models.TextField(blank=True)  # both are emptied once it is sent
    text = models.TextField(blank=True)
    tries = models.PositiveSmallIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    sent_at = models.DateTimeField(null=True)
    bounced_at = models.DateTimeField(null=True)
    complained_at = models.DateTimeField(null=True)
    unsubscribed_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["-pk"]
        indexes = [
            models.Index(fields=["company", "kind", "-id"]),
            models.Index(
                fields=["status", "retry_at"],
                condition=Q(status__in=("queued", "sending")),
                name="message_to_send",
            ),
        ]

    def __str__(self):
        return f"{self.subject} to {self.to}"

    @property
    def email(self):
        """The person, by the same name as in a campaign."""
        return self.to

    @property
    def tone(self):
        return self.TONES.get(self.status, "info")


class MonthlyEmails(CompanyOwnedModel):
    """How many emails a company sent in a calendar month."""

    month = models.DateField()  # its first day
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "month"], name="one_count_per_month")
        ]

    def __str__(self):
        return f"{self.month:%b %Y}: {self.count}"

    @staticmethod
    def this_month():
        return timezone.localdate().replace(day=1)


class SystemEmail(TimeStampedModel):
    """The mailbox for forgotten passwords. One row, saved only after a test through it worked.

    It is no SendingServer, so no company can ever send campaigns through it. `connect` takes it
    all the same."""

    kind = SendingServer.Kind.SMTP
    Security = SendingServer.Security

    from_email = models.EmailField("From address")
    host = models.CharField("Mail server", max_length=200)
    port = models.PositiveIntegerField(default=465)
    security = models.CharField(max_length=10, choices=Security, default=Security.TLS)
    username = models.CharField(max_length=200, blank=True)
    password = EncryptedTextField(blank=True)
    invitations = models.BooleanField("Also send team invitations", default=False)
    sign_ups = models.BooleanField("Also send free trial sign-up links", default=False)

    def __str__(self):
        return self.from_email

    @classmethod
    def current(cls):
        return cls.objects.first()


class WatchedIP(TimeStampedModel):
    """An address our emails come from. Looked up on the public spam lists every day."""

    ip = models.GenericIPAddressField("IP address", protocol="IPv4", unique=True)
    used_by = models.CharField(max_length=300, blank=True)  # worked out from the servers
    note = models.CharField("What it is for", max_length=100, blank=True)
    is_manual = models.BooleanField(default=False)  # added by root, so it is never dropped
    results = models.JSONField(default=dict)  # {list key: {"state": ..., "since": ...}}
    checked_at = models.DateTimeField(null=True)
    listed_since = models.DateTimeField(null=True)

    class Meta:
        ordering = ["ip"]

    def __str__(self):
        return self.ip
