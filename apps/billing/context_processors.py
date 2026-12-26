from .access import access_for


def billing(request):
    """`access` drives the notice at the top of the panel."""
    company = getattr(request, "company", None)
    return {"access": access_for(company)} if company is not None else {}
