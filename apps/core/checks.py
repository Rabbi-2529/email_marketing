from django.apps import apps
from django.conf import settings
from django.core.checks import Error, register

from .models import CompanyOwnedModel


def unowned_models(models, exempt):
    return [
        m for m in models if not issubclass(m, CompanyOwnedModel) and m._meta.label not in exempt
    ]


@register()
def every_model_has_an_owner(app_configs, **kwargs):
    """A new model must be company-owned, or listed on purpose as exempt."""
    ours = [m for m in apps.get_models() if m.__module__.startswith("apps.")]
    return [
        Error(
            f"{m._meta.label} is not company-owned.",
            hint="Inherit from CompanyOwnedModel, or add it to COMPANY_EXEMPT_MODELS.",
            obj=m,
            id="core.E001",
        )
        for m in unowned_models(ours, settings.COMPANY_EXEMPT_MODELS)
    ]
