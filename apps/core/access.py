"""Every page declares who may open it, in urls.py. A test refuses a page that does not."""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import render


def _guard(view, access, allowed, when_ended=False):
    from apps.billing.access import access_for

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not user.is_root and request.company is None:
            return render(request, "errors/company_inactive.html", status=403)
        if not allowed(user):
            raise PermissionDenied
        if (
            access.startswith("company:")
            and not when_ended
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and not access_for(request.company).can_write
        ):
            return render(request, "errors/read_only.html", status=403)
        return view(request, *args, **kwargs)

    wrapper.access = access
    return wrapper


def public(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        return view(request, *args, **kwargs)

    wrapper.access = "public"
    return wrapper


def signed_in(view):
    """Root and every company member."""
    return _guard(view, "signed_in", lambda user: True)


def root_only(view):
    return _guard(view, "root", lambda user: user.is_root)


def company_page(permission=None, when_ended=False):
    """Company members, with `permission` if one is given. Never root.

    When the package has expired the page still opens, but nothing on it can be changed, except
    with `when_ended`, for paying.
    """
    from apps.accounts.permissions import ALL_PERMISSIONS

    if permission is not None and permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")

    def decorate(view):
        return _guard(
            view,
            f"company:{permission or 'any'}",
            lambda user: not user.is_root and (permission is None or user.can(permission)),
            when_ended,
        )

    return decorate
