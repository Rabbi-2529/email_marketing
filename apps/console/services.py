from django.db import transaction

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.billing.models import SubscriptionEvent
from apps.billing.services import give_package
from apps.core.tenancy import company_context

from .forms import free_slug


@transaction.atomic
def create_company(form, by):
    """From a valid CompanyForm. Returns the company and its owner, who may still
    need a password."""
    data = form.cleaned_data
    company = form.save(commit=False)
    company.slug = free_slug(company.name)
    company.save()
    give_package(
        company, data["package"], is_trial=data["is_trial"], ends_on=data["ends_on"], by=by
    )
    owner = User.objects.create_user(
        data["owner_email"],
        data["password"] or None,
        company=company,
        role=Role.OWNER,
        full_name=data["owner_name"],
    )
    return company, owner


@transaction.atomic
def edit_company(form, by):
    """From a valid CompanyEditForm. Returns the person who got a new password, if any."""
    company, person = form.save(), form.cleaned_data["person"]
    if not form.cleaned_data["password"]:
        return None
    person.set_password(form.cleaned_data["password"])  # this also signs them out
    person.save(update_fields=["password"])
    with company_context(company):
        SubscriptionEvent.objects.create(text=f"Password set for {person.email}."[:300], by=by)
    return person
