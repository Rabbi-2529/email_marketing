from django.db import transaction

from apps.accounts.models import User
from apps.accounts.permissions import Role
from apps.billing.services import give_package

from .forms import free_slug


@transaction.atomic
def create_company(form, by):
    """From a valid CompanyForm. Returns the company and its owner, who still needs a
    password."""
    data = form.cleaned_data
    company = form.save(commit=False)
    company.slug = free_slug(company.name)
    company.save()
    give_package(
        company, data["package"], is_trial=data["is_trial"], ends_on=data["ends_on"], by=by
    )
    owner = User.objects.create_user(
        data["owner_email"], company=company, role=Role.OWNER, full_name=data["owner_name"]
    )
    return company, owner
