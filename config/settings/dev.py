from .base import *

DEBUG = True
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Without Redis, jobs wait as files in .queue until a local worker picks them up.
if not CELERY_BROKER_URL:
    _queue = BASE_DIR / ".queue"
    for _name in ("jobs", "done", "control"):
        (_queue / _name).mkdir(parents=True, exist_ok=True)
    CELERY_BROKER_URL = "filesystem://"
    CELERY_BROKER_TRANSPORT_OPTIONS = {
        "data_folder_in": _queue / "jobs",
        "data_folder_out": _queue / "jobs",
        "processed_folder": _queue / "done",
        "control_folder": _queue / "control",
        "store_processed": False,
    }
