"""Finding whose a secret is, before we know which company is asking."""

from .tenancy import bypass_company


def find_by_secret(model, **secret):
    """The one row with this secret, of whichever company. The caller must go on as that
    company. `secret` must be something nobody can guess."""
    with bypass_company():
        rows = model.objects.filter(**secret)
        if any(field.name == "company" for field in model._meta.fields):
            rows = rows.select_related("company")
        return rows.first()
