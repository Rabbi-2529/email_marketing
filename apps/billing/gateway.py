"""SSLCommerz, which takes cards, bKash, Nagad and bank accounts.

What the browser or a notice says about a payment proves nothing: anyone can send it. We only
believe what SSLCommerz itself answers when we ask about our own number.
"""

import json
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.urls import reverse

CURRENCY = "BDT"
TIMEOUT = 25
PAID = ("VALID", "VALIDATED")


class GatewayError(Exception):
    """The message is written for the person who pays."""


def _base(setup):
    return settings.SSLCOMMERZ_TEST if setup.is_test else settings.SSLCOMMERZ_LIVE


def _call(setup, path, data, post=False):
    base = _base(setup)
    body = urlencode({**data, "store_id": setup.store_id, "store_passwd": setup.store_password})
    request = Request(f"{base}{path}", body.encode()) if post else Request(f"{base}{path}?{body}")  # noqa: S310
    try:
        with urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310  our own setting
            found = json.loads(answer.read(1_000_000))
    except (URLError, OSError, ValueError):
        raise GatewayError(
            "The payment page cannot be reached just now. Try again in a minute."
        ) from None
    if not isinstance(found, dict):
        raise GatewayError("The payment page gave an answer we do not understand.")
    return found


def start(setup, checkout, *, name, email, phone):
    """Returns the address where the customer pays."""
    back = {
        f"{name}_url": settings.SITE_URL + reverse(f"billing:{view}", args=[checkout.number])
        for name, view in (("success", "back"), ("fail", "back"), ("cancel", "back"),
                           ("ipn", "notice"))
    }  # fmt: skip
    found = _call(
        setup,
        "/gwprocess/v4/api.php",
        {
            **back,
            "total_amount": f"{checkout.amount:.2f}",
            "currency": CURRENCY,
            "tran_id": checkout.number,
            "cus_name": name[:50],
            "cus_email": email[:50],
            "cus_phone": phone,
            "cus_add1": "Not given",
            "cus_city": "Dhaka",
            "cus_country": "Bangladesh",
            "shipping_method": "NO",
            "num_of_item": 1,
            "product_name": checkout.package.name[:100],
            "product_category": "Software",
            "product_profile": "non-physical-goods",
        },
        post=True,
    )
    address = str(found.get("GatewayPageURL") or "")
    if found.get("status") != "SUCCESS" or not address.startswith(("https://", _base(setup))):
        raise GatewayError("The payment could not be started. Try again, or pay another way.")
    return address


def find(setup, checkout):
    """What SSLCommerz knows about it: ("paid" or "check", why), or None if it is not paid."""
    found = _call(
        setup,
        "/validator/api/merchantTransIDvalidationAPI.php",
        {"tran_id": checkout.number, "v": 1, "format": "json"},
    )
    for one in found.get("element") or []:
        if one.get("tran_id") != checkout.number or one.get("status") not in PAID:
            continue
        currency = one.get("currency_type") or one.get("currency")
        try:
            right = abs(float(one.get("amount")) - float(checkout.amount)) < 0.011
        except (TypeError, ValueError):
            right = False
        if not right or currency != CURRENCY:
            return "check", f"Paid {one.get('amount')} {currency} instead of {checkout.amount}."
        if str(one.get("risk_level", "0")) == "1":
            return "check", "SSLCommerz marked this payment as risky."
        return "paid", str(one.get("card_type") or "")
    return None
