from django.utils.safestring import mark_safe

from .models import Application
from .services import get_branding


def branding(request):
    company = getattr(request, "company", None)
    user = getattr(request, "user", None)
    look = get_branding(company)
    if not hasattr(request, "application"):
        request.application = Application.current()
    return {
        "branding": look,
        "product_name": request.application.title,
        "application": request.application,
        "brand_name": look.display_name or (company.name if company else request.application.title),
        # Safe: built only from validated hex colours and our own constants.
        "theme_css": mark_safe(look.css),  # noqa: S308
        "theme_mode": user.theme if user is not None and user.is_authenticated else "system",
    }
