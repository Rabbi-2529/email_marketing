from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from apps.core.fields import EncryptedTextField
from apps.core.models import CompanyOwnedModel, TimeStampedModel

# What a package limits, and the switches it turns on. None means unlimited.
LIMITS = {
    "emails": "Emails per month",
    "contacts": "Contacts",
    "users": "Team members",
    "domains": "Sending domains",
    "automations": "Automations",
}
FEATURES = {
    "api": "API and webhooks",
    "ab_testing": "A/B testing",
    "no_footer": "Emails without our footer",
}


class LimitFields(models.Model):
    emails = models.PositiveIntegerField(LIMITS["emails"], null=True, blank=True)
    contacts = models.PositiveIntegerField(LIMITS["contacts"], null=True, blank=True)
    users = models.PositiveIntegerField(LIMITS["users"], null=True, blank=True)
    domains = models.PositiveIntegerField(LIMITS["domains"], null=True, blank=True)
    automations = models.PositiveIntegerField(LIMITS["automations"], null=True, blank=True)
    api = models.BooleanField(FEATURES["api"], default=False)
    ab_testing = models.BooleanField(FEATURES["ab_testing"], default=False)
    no_footer = models.BooleanField(FEATURES["no_footer"], default=False)

    class Meta:
        abstract = True

    def copy_limits_from(self, other):
        for name in (*LIMITS, *FEATURES):
            setattr(self, name, getattr(other, name))


class Package(LimitFields, TimeStampedModel):
    """What root sells. Never deleted: old subscriptions and payments point at it."""

    class Status(models.TextChoices):
        PUBLIC = "public", "Public"
        HIDDEN = "hidden", "Hidden"
        RETIRED = "retired", "Retired"

    name = models.CharField(max_length=60, unique=True)
    description = models.CharField(max_length=200, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    months = models.PositiveSmallIntegerField(
        "Months per payment", default=1, validators=[MinValueValidator(1)]
    )
    status = models.CharField(
        max_length=10,
        choices=Status,
        default=Status.PUBLIC,
        help_text="Public is for everyone, hidden is for companies you choose, "
        "retired cannot be given to anyone new.",
    )
    position = models.PositiveSmallIntegerField(default=0, help_text="Lower numbers come first.")

    class Meta:
        ordering = ["position", "price", "pk"]

    def __str__(self):
        return self.name


class Subscription(LimitFields, CompanyOwnedModel):
    """The package one company has now.

    The limits are a copy taken when the package was given or renewed, so editing a package
    does not change what a company has already paid for.
    """

    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="+")
    is_trial = models.BooleanField(default=False)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True, help_text="Empty means it never ends.")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company"], name="one_subscription_per_company")
        ]

    def __str__(self):
        return f"{self.package} until {self.ends_on or 'further notice'}"


class LimitOverride(CompanyOwnedModel):
    """One limit root changed for one company. Survives renewals and package changes."""

    key = models.CharField(max_length=20)
    value = models.PositiveIntegerField(null=True)  # None is unlimited; features use 1 and 0

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "key"], name="one_override_per_limit")
        ]

    def __str__(self):
        return f"{self.key}: {self.value}"


class Payment(CompanyOwnedModel):
    """Money received. A mistake is voided, never deleted."""

    class Method(models.TextChoices):
        BKASH = "bkash", "bKash"
        NAGAD = "nagad", "Nagad"
        BANK = "bank", "Bank transfer"
        CARD = "card", "Card"
        CASH = "cash", "Cash"
        ONLINE = "online", "Online (SSLCommerz)"
        OTHER = "other", "Other"

    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    method = models.CharField(max_length=10, choices=Method)
    reference = models.CharField(max_length=80, blank=True, help_text="Transaction number.")
    paid_on = models.DateField()
    covers_from = models.DateField()
    covers_to = models.DateField()
    # Moving to another package turns what is left of earlier payments into days of the new one.
    # That worth is carried here, and the earlier payments are used up.
    credit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    is_used_up = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    voided_at = models.DateTimeField(null=True)
    void_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            # The same bKash or bank transaction cannot be entered twice.
            models.UniqueConstraint(
                fields=["method", "reference"],
                condition=~Q(reference="") & Q(voided_at__isnull=True),
                name="payment_reference_used_once",
            )
        ]

    def __str__(self):
        return self.number

    @property
    def number(self):
        return f"PAY-{self.pk:05d}"


class SubscriptionEvent(CompanyOwnedModel):
    """History of everything root did to a company's subscription."""

    text = models.CharField(max_length=300)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return self.text


class PaymentSetup(TimeStampedModel):
    """How companies can pay by themselves. One row, filled in by root."""

    store_id = models.CharField("Store ID", max_length=100, blank=True)
    store_password = EncryptedTextField("Store password", blank=True, default="")
    is_test = models.BooleanField(
        "Test store (sandbox)", default=True, help_text="No real money moves with a test store."
    )
    manual = models.TextField(
        "How to pay by hand",
        max_length=1000,
        blank=True,
        help_text="Such as your bKash number or bank account. The customer sends the money, types "
        "the transaction number, and you confirm it. Empty switches this off.",
    )

    def __str__(self):
        return "Payment setup"

    @property
    def is_online(self):
        return bool(self.store_id and self.store_password)

    @classmethod
    def current(cls):
        return cls.objects.first() or cls()


class Checkout(CompanyOwnedModel):
    """One try to pay. It becomes a Payment only when the bank or root says the money is there."""

    class Status(models.TextChoices):
        OPEN = "open", "Not paid yet"
        CHECK = "check", "Waiting for confirmation"
        PAID = "paid", "Paid"
        CLOSED = "closed", "Not paid"

    TONES = {Status.PAID: "ok", Status.CHECK: "warn", Status.CLOSED: "bad"}

    number = models.CharField(max_length=30, unique=True)  # what the gateway calls tran_id
    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    months = models.PositiveSmallIntegerField()
    method = models.CharField(max_length=10, choices=Payment.Method)
    reference = models.CharField("Transaction number", max_length=80, blank=True)
    status = models.CharField(max_length=10, choices=Status, default=Status.OPEN)
    note = models.CharField(max_length=300, blank=True)
    payment = models.OneToOneField(
        Payment, on_delete=models.SET_NULL, null=True, related_name="checkout"
    )
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )

    class Meta:
        ordering = ["-pk"]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return self.number

    @property
    def tone(self):
        return self.TONES.get(self.status, "plain")
