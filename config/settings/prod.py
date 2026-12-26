from django.core.exceptions import ImproperlyConfigured

from .base import *

DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = 60  # keep connections, opening one takes longer than a page
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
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
# Only used for emails that root's mailbox under Password emails does not send.
_mail = env.email_url("EMAIL_URL", default="consolemail://")
SYSTEM_EMAIL_FALLBACK = _mail.pop("EMAIL_BACKEND")
SYSTEM_EMAIL_NEEDED = True
vars().update(_mail)

BEHIND_PROXY = env.bool("BEHIND_PROXY", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
# How long browsers insist on HTTPS. Raise it to 31536000 (a year) once HTTPS has proven stable.
SECURE_HSTS_SECONDS = env.int("HSTS_SECONDS", default=3600)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Problems go to the system log, and by email to ADMIN_EMAILS.
ADMINS = [(address, address) for address in env.list("ADMIN_EMAILS", default=[])]
SERVER_EMAIL = DEFAULT_FROM_EMAIL
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"line": {"format": "{levelname} {name}: {message}", "style": "{"}},
    "filters": {"new": {"()": "apps.core.logs.OncePerHour"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "line"},
        "mail": {
            "class": "django.utils.log.AdminEmailHandler",
            "email_backend": SYSTEM_EMAIL_FALLBACK,  # root's mailbox is for passwords
            "level": "ERROR",
            "filters": ["new"],
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console", "mail"], "level": "INFO", "propagate": False},
        "apps": {"handlers": ["console", "mail"], "level": "INFO", "propagate": False},
        # Somebody asking for another host name is noise, not a problem of ours.
        "django.security.DisallowedHost": {"handlers": [], "propagate": False},
    },
}
