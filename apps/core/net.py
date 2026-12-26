from django.conf import settings


def client_ip(request):
    """The visitor's address. Trusts the proxy header only when we run behind our own proxy."""
    if settings.BEHIND_PROXY:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            # Our proxy appends the address it saw, so only the last one is trustworthy.
            return forwarded.split(",")[-1].strip()
    return request.META.get("REMOTE_ADDR") or None
