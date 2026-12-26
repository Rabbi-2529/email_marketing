"""What every API address shares: the key, the company, limits, repeats and errors."""

import hashlib
import json
from functools import wraps

from django.conf import settings
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.http import Http404
from rest_framework import serializers
from rest_framework.exceptions import APIException, ParseError
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView, exception_handler

from apps.billing.access import LimitReached, access_for
from apps.billing.services import BillingError
from apps.campaigns.services import CampaignError
from apps.contacts.reader import MAX_BYTES, FileProblem
from apps.core.tenancy import company_context
from apps.sending.mail import CannotSend
from apps.templates_lib.details import TooLong

from . import keys
from .models import ApiKey, RootKey, SavedAnswer

LARGEST = 10 * 1024 * 1024


class Refused(APIException):
    """Any answer that is not a success. `code` is for programs, the text for people."""

    def __init__(self, status, code, text):
        super().__init__(text, code)
        self.status_code = status


# --- Errors -----------------------------------------------------------------

OURS = {
    CannotSend: (422, "cannot_send"),
    TooLong: (422, "cannot_send"),
    LimitReached: (403, "limit_reached"),
    CampaignError: (409, "not_possible"),
    BillingError: (409, "not_possible"),
    FileProblem: (400, "invalid"),
    RequestDataTooBig: (413, "too_large"),
}


def _first(detail, path=""):
    """The first problem in a nested set of them, as one sentence with its place."""
    if isinstance(detail, dict):
        for name, inner in detail.items():
            place = f"[{name}]" if isinstance(name, int) else f".{name}"
            here = path if name == "non_field_errors" else f"{path}{place}".strip(".")
            if found := _first(inner, here):
                return found
        return ""
    if isinstance(detail, list):
        for number, inner in enumerate(detail):
            here = path if isinstance(inner, str) else f"{path}[{number}]"
            if inner and (found := _first(inner, here)):
                return found
        return ""
    return f"{path}: {detail}" if path else str(detail)


def on_error(error, context):
    """Every error looks the same: {"error": {"code", "message", "fields"}}."""
    for kind, (status, code) in OURS.items():
        if isinstance(error, kind):
            error = Refused(status, code, str(error))
            break
    if isinstance(error, Http404):
        error = Refused(404, "not_found", "There is no such thing here.")
    if isinstance(error, PermissionDenied):
        error = Refused(403, "not_allowed", "This is not allowed.")
    answer = exception_handler(error, context)
    if answer is None:
        return None
    body = {"code": getattr(error.detail, "code", "invalid"), "message": _first(error.detail)}
    if isinstance(error, serializers.ValidationError):
        body = {"code": "invalid", "message": _first(error.detail), "fields": error.detail}
    answer.data = {"error": body}
    return answer


# --- Limits -----------------------------------------------------------------


class PerKey(SimpleRateThrottle):
    scope = "key"

    def get_rate(self):
        return f"{settings.API_PER_MINUTE}/min"

    def get_cache_key(self, request, view):
        return f"api:{type(view.key).__name__}:{view.key.pk}"


# --- Addresses --------------------------------------------------------------


class Endpoint(APIView):
    throttle_classes = [PerKey]
    key_model = ApiKey
    key = None

    def dispatch(self, request, *args, **kwargs):
        self.key = keys.find(request, self.key_model)
        company = getattr(self.key, "company", None)
        self.company = request.company = company
        with company_context(company):
            return super().dispatch(request, *args, **kwargs)

    def check_permissions(self, request):
        if self.key is None:
            raise Refused(401, "no_key", "Send a working key as: Authorization: Bearer <key>")
        size = request.META.get("CONTENT_LENGTH") or "0"
        is_file = request.content_type.startswith("multipart/")
        if size.isdecimal() and int(size) > (MAX_BYTES + 100_000 if is_file else LARGEST):
            raise Refused(413, "too_large", "This request is too large.")

    def handle_exception(self, exc):
        answer = super().handle_exception(exc)
        if answer.status_code == 401:
            answer["WWW-Authenticate"] = "Bearer"
        return answer

    def read(self, serializer, **options):
        """The checked input."""
        found = serializer(data=self.request.data, **options)
        found.is_valid(raise_exception=True)
        return found.validated_data

    def number(self, name, default, most):
        text = self.request.query_params.get(name, "")
        if not text:
            return default
        if not text.isdecimal() or len(text) > 18:
            raise ParseError(f"{name} must be a whole number.")
        return min(int(text), most)

    def page(self, rows, show, newest_first=False):
        """One page. `next` goes back in as `after`, and is null on the last page."""
        limit = max(self.number("limit", 50, 200), 1)
        if after := self.number("after", 0, 10**18):
            rows = rows.filter(**{"pk__lt" if newest_first else "pk__gt": after})
        found = list(rows.order_by("-pk" if newest_first else "pk")[: limit + 1])
        more = len(found) > limit
        found = found[:limit]
        return Response({"data": show(found), "next": found[-1].pk if more else None})


class CompanyEndpoint(Endpoint):
    """`scopes` names the permission each method needs. None: any key will do."""

    scopes = {}

    def check_permissions(self, request):
        super().check_permissions(request)
        access = access_for(self.company)
        if not self.company.is_active:
            raise Refused(403, "suspended", "This company is suspended.")
        if not access.has("api"):
            raise Refused(403, "not_in_package", "Your package does not include the API.")
        need = self.scopes.get(request.method, "")
        if need and need not in self.key.scopes:
            raise Refused(403, "missing_permission", f"This key does not have {need}.")
        if request.method not in ("GET", "HEAD", "OPTIONS") and not access.can_write:
            raise Refused(403, "package_ended", "Your package has ended, so nothing can change.")


class RootEndpoint(Endpoint):
    key_model = RootKey


def api(view):
    """For urls.py, in place of the panel's access rules."""
    function = view.as_view()
    function.access = "api"
    return function


# --- Repeats ----------------------------------------------------------------


def once(method):
    """With an Idempotency-Key, a repeated request does nothing and gets the first answer.

    The answer is saved in the same transaction as the work, so there is never one without the
    other. A second request at the same moment waits for the first at the unique key.
    """

    @wraps(method)
    def wrapper(self, request, *args, **kwargs):
        name = request.headers.get("Idempotency-Key", "").strip()
        if not name:
            return method(self, request, *args, **kwargs)
        if len(name) > 100:
            raise ParseError("The Idempotency-Key may have 100 characters.")
        sent = json.dumps(request.data, sort_keys=True, default=_describe)
        mark = hashlib.sha256(f"{request.path}\n{sent}".encode()).hexdigest()
        try:
            with transaction.atomic():
                saved = SavedAnswer.objects.create(key=name, mark=mark)
                answer = method(self, request, *args, **kwargs)
                saved.status = answer.status_code
                saved.answer = json.loads(json.dumps(answer.data, cls=DjangoJSONEncoder))
                if isinstance(saved.answer, dict):
                    saved.answer.pop("secret", None)  # shown once, and never kept readable
                saved.save()
                return answer
        except IntegrityError:
            saved = SavedAnswer.objects.filter(key=name).first()
            if saved is None:
                raise
        if saved.mark != mark:
            raise Refused(422, "key_used", "This Idempotency-Key was used for another request.")
        return Response(saved.answer, saved.status, headers={"Idempotency-Replayed": "true"})

    return wrapper


def _describe(value):
    return f"{getattr(value, 'name', '')} {getattr(value, 'size', '')}".strip() or str(value)


# --- Fields -----------------------------------------------------------------


class Own(serializers.IntegerField):
    """The id of something of this company. Gives the thing itself."""

    def __init__(self, model, **kwargs):
        self.model = model
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        number = super().to_internal_value(data)
        found = self.model.objects.filter(pk=number).first() if 0 < number < 10**18 else None
        if found is None:
            raise serializers.ValidationError(f"{number} does not exist.")
        return found


def own_list(model, **kwargs):
    return serializers.ListField(
        child=Own(model), required=False, max_length=100, **{"allow_empty": True, **kwargs}
    )
