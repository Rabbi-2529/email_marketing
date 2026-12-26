import os

os.environ.setdefault("SECRET_KEY", "test-only-key")

from .base import *  # noqa: E402

# In-memory SQLite by default. Set TEST_DATABASE_URL to run the suite on PostgreSQL.
DATABASES = {"default": env.db("TEST_DATABASE_URL", default="sqlite://:memory:")}
INSTALLED_APPS += ["tests.testapp"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = SYSTEM_EMAIL_FALLBACK = "django.core.mail.backends.locmem.EmailBackend"
CELERY_BROKER_URL = "memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
WEBHOOKS_TO_PRIVATE_ADDRESSES = True
