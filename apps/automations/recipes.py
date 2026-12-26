# ruff: noqa: E501
"""Ready automations to start from. Times are in minutes."""

from apps.templates_lib.models import EmailKind

from .models import Automation, Step

T, S = Automation.Trigger, Step.Kind
HOUR, DAY = 60, 1440

RECIPES = {
    "welcome": {
        "name": "Welcome series",
        "help": "Greet new people, tell them who you are, then make a first offer.",
        "icon": "mail",
        "trigger": T.LIST,
        "steps": [
            (S.EMAIL, {
                "kind": EmailKind.WELCOME,
                "without": ("coupon", "social"),
                "blocks": {"hero": {"button": ""}},
            }),
            (S.WAIT, 2 * DAY),
            (S.EMAIL, {
                "kind": EmailKind.PLAIN,
                "subject": "{{first_name|Hello}}, a few words about us",
                "preheader": "Who we are, and how we can help.",
                "blocks": {"text": {"text": "<p>Hi {{first_name|there}},</p><p>Two days ago you joined us. Here is who we are, and what people like most about us.</p><p>Do you have a question? Just reply to this email.</p>"}},
            }),
            (S.WAIT, 3 * DAY),
            (S.EMAIL, {
                "kind": EmailKind.WELCOME,
                "subject": "A small gift for your first order",
                "preheader": "Because you are new here.",
                "without": ("text", "social"),
                "blocks": {
                    "hero": {"title": "Something for you, {{first_name|friend}}", "text": "<p>Use this code with your first order.</p>", "button": ""},
                },
            }),
        ],
    },
    "birthday": {
        "name": "Birthday",
        "help": "A warm wish on the day itself, every year.",
        "icon": "calendar",
        "trigger": T.DATE,
        "steps": [
            (S.EMAIL, {
                "kind": EmailKind.FESTIVAL,
                "subject": "Happy birthday, {{first_name|friend}}!",
                "preheader": "A small present from {{company}}.",
                "without": ("picture",),
                "blocks": {
                    "hero": {"title": "Happy birthday, {{first_name|friend}}!", "text": "<p>We hope you have a wonderful day.</p>"},
                    "text": {"text": "<p>Thank you for being with us. Here is a small present for you.</p>"},
                    "coupon": {"title": "Your birthday present", "code": "BIRTHDAY"},
                },
            }),
        ],
    },
    "cart": {
        "name": "Abandoned cart",
        "help": "Remind people who put things in the cart but did not order. Your shop tells us through the API.",
        "icon": "box",
        "trigger": T.CART,
        "steps": [
            (S.WAIT, HOUR),
            (S.EMAIL, {
                "kind": EmailKind.CART,
                "without": ("products",),
                "blocks": {"hero": {"text": "<p>We kept your cart for you: {{cart_items|your items}}, {{cart_total}}.</p>", "button": "Back to my cart", "link": ""}},
            }),
            (S.WAIT, DAY),
            (S.EMAIL, {
                "kind": EmailKind.CART,
                "subject": "Last call for your cart",
                "preheader": "We cannot keep it much longer.",
                "without": ("products",),
                "blocks": {"hero": {"title": "Shall we keep it for you?", "text": "<p>{{cart_items|Your items}} are still waiting.</p>", "button": "Finish my order", "link": ""}},
            }),
        ],
    },
    "blank": {
        "name": "New automation",
        "help": "Choose what starts it, and add your own steps.",
        "icon": "plus",
        "trigger": T.LIST,
        "steps": [],
    },
}  # fmt: skip
