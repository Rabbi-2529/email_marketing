from django.core.exceptions import ImproperlyConfigured

from .base import *

DATABASES = {"default": env.db("DATABASE_URL")}
if "postgresql" not in DATABASES["default"]["ENGINE"]:
    raise ImproperlyConfigured("Production requires a PostgreSQL DATABASE_URL.")

if not SITE_URL.startswith("https://"):
    raise ImproperlyConfigured("Production requires SITE_URL, such as https://mail.example.com.")
if not ENCRYPTION_KEYS:
    raise ImproperlyConfigured("Production requires ENCRYPTION_KEYS. See .env.example.")

CELERY_BROKER_URL = env("REDIS_URL")
# A job not finished in this time is given to another worker.
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}

# Shared by all processes, so the API's limits count every request.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("REDIS_URL"),
        "KEY_PREFIX": "cache",
    }
}

CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
# The panel's own mail: invitations and password resets. Campaigns use the root console's servers.
vars().update(env.email_url("EMAIL_URL"))

BEHIND_PROXY = env.bool("BEHIND_PROXY", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
SECURE_HSTS_SECONDS = 3600  # raise once HTTPS has proven stable
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
