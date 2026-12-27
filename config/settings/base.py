"""Settings shared by every environment."""

from pathlib import Path

import environ
from celery.schedules import crontab
from kombu import Queue

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
PRODUCT_NAME = env("PRODUCT_NAME", default="Email Marketing")
CURRENCY_SYMBOL = env("CURRENCY_SYMBOL", default="\u09f3")
# Where this site lives. Pictures and links in emails start with it.
SITE_URL = env("SITE_URL", default="http://localhost:8010").rstrip("/")
SIGNUP_OPEN = env.bool("SIGNUP_OPEN", default=True)  # may visitors open an account themselves?
TRIAL_DAYS = env.int("TRIAL_DAYS", default=14)
TRIAL_EMAILS = env.int("TRIAL_EMAILS", default=500)  # a month, however large the package is
SSLCOMMERZ_LIVE = env("SSLCOMMERZ_LIVE", default="https://securepay.sslcommerz.com")
SSLCOMMERZ_TEST = env("SSLCOMMERZ_TEST", default="https://sandbox.sslcommerz.com")
GRACE_DAYS = env.int("GRACE_DAYS", default=7)  # after a paid package ends, before read-only
BEHIND_PROXY = env.bool("BEHIND_PROXY", default=False)

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "apps.core",
    "apps.companies",
    "apps.accounts",
    "apps.billing",
    "apps.branding",
    "apps.contacts",
    "apps.sending",
    "apps.templates_lib",
    "apps.webhooks",
    "apps.campaigns",
    "apps.automations",
    "apps.reports",
    "apps.api",
    "apps.website",
    "apps.dashboard",
    "apps.console",
]

# Models in our own apps that do not belong to one company. A system check refuses to
# start the project if a model is neither company-owned nor listed here.
COMPANY_EXEMPT_MODELS = [
    "api.RootKey",  # root's own keys
    "branding.Application",  # the name and logo of the whole service
    "companies.Company",
    "accounts.User",  # root has no company, and login happens before one is known
    "accounts.LoginActivity",  # includes attempts on unknown emails
    "sending.SystemEmail",  # the mailbox for forgotten passwords
    "sending.WatchedIP",  # the addresses of those services
    "sending.SendingServer",  # root's mail services, shared by everyone
    "billing.Package",  # the price list, shared by everyone
    "billing.PaymentSetup",  # how everyone can pay
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "apps.core.middleware.SafetyHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.core.middleware.CompanyMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.product",
                "apps.core.context_processors.panel",
                "apps.branding.context_processors.branding",
                "apps.billing.context_processors.billing",
            ],
        },
    },
]

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{(BASE_DIR / 'db.sqlite3').as_posix()}")
}
if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    # Lets the website and a background worker use the same file without lock errors.
    DATABASES["default"]["OPTIONS"] = {
        "timeout": 30,
        "transaction_mode": "IMMEDIATE",
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "core:start"
LOGOUT_REDIRECT_URL = "accounts:login"
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24 * 3

# Failed sign-ins allowed within the window, before further tries are refused.
LOGIN_WINDOW_MINUTES = 15
LOGIN_MAX_FAILS_PER_EMAIL = 5
LOGIN_MAX_FAILS_PER_IP = 30
RESETS_PER_EMAIL, RESETS_PER_IP = 3, 20  # password emails in an hour
INVITES_A_DAY = env.int("INVITES_A_DAY", default=30)  # that one company may send

# Protects stored passwords and keys. The first encrypts; older ones can still decrypt.
ENCRYPTION_KEYS = env.list("ENCRYPTION_KEYS", default=[])
PDF_FONTS = []  # [(regular.ttf, bold.ttf)] to use before the ones reports/pdf.py finds by itself
MAIL_HOSTNAME = env("MAIL_HOSTNAME", default="localhost")  # how we greet SMTP servers
DNS_SERVERS = env.list("DNS_SERVERS", default=[])  # empty uses the computer's own

# Our own emails go through root's mailbox under Password emails, else through this one.
EMAIL_BACKEND = "apps.sending.system.Backend"
SYSTEM_EMAIL_FALLBACK = "django.core.mail.backends.console.EmailBackend"
SYSTEM_EMAIL_NEEDED = False  # in production, refuse instead of only writing them to the log
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@localhost")

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("bn", "বাংলা")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = env("TIME_ZONE", default="Asia/Dhaka")
USE_I18N = True
USE_TZ = True

CAMPAIGN_LANES = env.int("CAMPAIGN_LANES", default=4)  # how many batches of one campaign at once

# Background jobs. Run a worker with: celery -A config worker
CELERY_BROKER_URL = env("REDIS_URL", default="")
CELERY_TASK_IGNORE_RESULT = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TIMEZONE = TIME_ZONE
# Order emails and webhooks wait in their own queue, so a big campaign cannot hold them up. A
# worker takes from both. To keep one free for them, start another with: -Q quick
CELERY_TASK_DEFAULT_QUEUE = "celery"
CELERY_TASK_QUEUES = [Queue(name, routing_key=name) for name in ("quick", "celery")]
CELERY_TASK_ROUTES = {"apps.api.*": {"queue": "quick"}, "apps.webhooks.*": {"queue": "quick"}}
CELERY_BEAT_SCHEDULE = {
    # Starts campaigns that are due, and picks up those a restart left behind.
    "campaigns": {"task": "apps.campaigns.tasks.wake_campaigns", "schedule": 60},
    # Moves people through automations, and lets new ones in.
    "automations": {"task": "apps.automations.tasks.wake_automations", "schedule": 60},
    # Asks the gateway about payments whose answer never reached us.
    "payments": {"task": "apps.billing.tasks.wake_checkouts", "schedule": 600},
    "single-emails": {"task": "apps.api.tasks.wake_messages", "schedule": 60},
    "webhooks": {"task": "apps.webhooks.tasks.wake_webhooks", "schedule": 60},
    "clean-up": {"task": "apps.webhooks.tasks.clean_webhooks", "schedule": crontab(hour=4)},
    "clean-up-imports": {
        "task": "apps.contacts.tasks.clean_imports",
        "schedule": crontab(hour=4, minute=20),
    },
    "clean-up-api": {
        "task": "apps.api.tasks.clean_answers",
        "schedule": crontab(hour=4, minute=10),
    },
    "returned-emails": {
        "task": "apps.campaigns.tasks.read_returned_emails",
        "schedule": 300,
    },
    "recheck-domains": {
        "task": "apps.sending.tasks.recheck_all_domains",
        "schedule": crontab(hour=3, minute=30),
    },
    "ip-health": {
        "task": "apps.sending.tasks.check_ip_health",
        "schedule": crontab(hour=5, minute=15),
    },
}

# --- The API -----------------------------------------------------------------
API_PER_MINUTE = env.int("API_PER_MINUTE", default=600)  # requests with one key
WEBHOOKS_TO_PRIVATE_ADDRESSES = False  # only for trying them out on this computer
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],  # apps/api/base.py checks the key
    "DEFAULT_PERMISSION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.api.base.on_error",
    "UNAUTHENTICATED_USER": None,
}
SPECTACULAR_SETTINGS = {
    "TITLE": "API",  # the name comes from root, see apps.api.docs
    "VERSION": "1",
    "SERVERS": [{"url": SITE_URL}],
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_GENERATE_CHOICE_DESCRIPTION": False,
    "APPEND_COMPONENTS": {"securitySchemes": {"key": {"type": "http", "scheme": "bearer"}}},
    "SECURITY": [{"key": []}],
}

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
# Uploaded contact files. Never served by the web server.
PRIVATE_ROOT = BASE_DIR / "private"
