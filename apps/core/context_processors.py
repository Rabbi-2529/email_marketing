from django.conf import settings

from .menu import build_menu


def product(request):
    return {"product_name": settings.PRODUCT_NAME}


def panel(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    if not user.is_root and getattr(request, "company", None) is None:
        return {}
    return {"menu": build_menu(user, request.path)}
