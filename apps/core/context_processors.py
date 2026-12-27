from django.conf import settings
from django.utils.translation import get_language, gettext

from apps.billing.usage import room
from apps.sending.models import WatchedIP

from .menu import build_menu, current

# What the scripts say. They look their words up in the page.
SCRIPT_WORDS = (
    "Reading the file",
    "The file could not be read.",
    "{n} row found",
    "{n} rows found",
    "Choose",
    "Search",
    "Nothing to show",
    "Nothing here yet.",
    "No match. Try a shorter search.",
    "{start} to {end} of {total}",
    "{menu} per page",
    "Loading",
    "Copied",
    "Pause",
    "Play",
    "Select and copy",
    "That did not work. Check your connection and try again.",
    "We could not tell if it was sent. Look under Campaign before you try again.",
    "Schedule this email for {who}?",
    "Send this email to {who} now?",
    "the chosen groups",
    "the chosen employees",
    "these people",
    "up to {n} person",
    "up to {n} people",
)


def product(request):
    """The words of the scripts, if they are not in English."""
    context = {}
    if get_language() != settings.LANGUAGE_CODE:
        context["script_words"] = {text: gettext(text) for text in SCRIPT_WORDS}
    return context


def panel(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    if not user.is_root and getattr(request, "company", None) is None:
        return {}
    menu = build_menu(user, request.path)
    context = {"menu": menu, "here": current(menu)}
    if user.is_root:
        context["listed_ips"] = list(WatchedIP.objects.exclude(listed_since=None))
    if not user.is_root and user.can("campaigns.send"):
        context["emails_left"] = room(request.company, "emails")
        context["shows_balance"] = True
    return context
