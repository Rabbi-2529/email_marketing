from apps.billing.models import Package
from apps.billing.services import give_package
from apps.companies.models import Company


def make_package(name="Test", **values):
    return Package.objects.get_or_create(name=name, defaults={"price": 100, **values})[0]


def make_company(name, slug, **limits):
    """A company with a working package. Unlimited unless told otherwise."""
    company = Company.objects.create(name=name, slug=slug)
    package = make_package(f"For {slug}", **limits) if limits else make_package()
    give_package(company, package, is_trial=False, ends_on=None)
    return company
