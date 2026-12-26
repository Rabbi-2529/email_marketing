import time

from .base import *

DEBUG = True
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Without Redis, jobs wait as files in .queue until a local worker picks them up.
if not CELERY_BROKER_URL:
    _queue = BASE_DIR / ".queue"
    for _name in ("jobs", "done", "control"):
        (_queue / _name).mkdir(parents=True, exist_ok=True)
    for _old in (_queue / "done").glob("*.msg"):
        if time.time() - _old.stat().st_mtime > 3600:
            _old.unlink(missing_ok=True)
    CELERY_BROKER_URL = "filesystem://"
    CELERY_BROKER_TRANSPORT_OPTIONS = {
        "data_folder_in": _queue / "jobs",
        "data_folder_out": _queue / "jobs",
        "processed_folder": _queue / "done",
        "control_folder": _queue / "control",
        # On the same drive, so taking a job is one step and two workers never take the same.
        "store_processed": True,
    }
WEBHOOKS_TO_PRIVATE_ADDRESSES = True
