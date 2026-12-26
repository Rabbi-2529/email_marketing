# ruff: noqa: E501
"""A ready design for each type of email. They take the company's colours when shown."""

from datetime import timedelta

from django.utils import timezone

from .blocks import new_block as b
from .models import EmailKind as K

HI = "<p>Hi {{first_name|there}},</p>"


def _later(days):
    return (timezone.localtime() + timedelta(days=days)).strftime("%Y-%m-%dT20:00")


def _items(*pairs, button="Buy"):
    return [{"name": name, "price": price, "button": button} for name, price in pairs]


def _newsletter():
    return (
        "This month at {{company}}",
        "Three short stories, made for you.",
        [
            b("header"),
            b(
                "hero",
                title="What’s new this month",
                text="<p>Three short stories, one minute each.</p>",
            ),
            b(
                "text",
                text=f"{HI}<p>Here is what we have been working on, and what comes next.</p>",
                align="left",
            ),
            b("picture", alt="This month’s main story"),
            b(
                "text",
                text="<p><strong>The main story</strong></p><p>Say in two or three sentences why it matters to your readers.</p>",
                align="left",
            ),
            b("button", button="Read the story"),
            b("divider"),
            b(
                "text",
                text="<p><strong>In short</strong></p><ul><li>Something new in the shop</li><li>A date to remember</li><li>A tip worth keeping</li></ul>",
                align="left",
            ),
            b("social", items=[{"name": "Facebook"}, {"name": "Instagram"}]),
        ],
    )


def _offer():
    return (
        "{{first_name|Friend}}, 20% off until Sunday",
        "Your code is inside.",
        [
            b("header"),
            b(
                "hero",
                title="20% off everything",
                tone="main",
                text="<p>Three days only. Use your code at checkout.</p>",
                button="Shop now",
            ),
            b(
                "coupon",
                title="Your code",
                code="SAVE20",
                note="Works once per person. Cannot be combined with other offers.",
            ),
            b("countdown", ends=_later(3)),
            b("products", items=_items(("Product one", "৳ 800"), ("Product two", "৳ 1,200"))),
        ],
    )


def _launch():
    return (
        "It’s here: our newest product",
        "Be the first to see it.",
        [
            b("header"),
            b(
                "hero",
                title="Say hello to something new",
                tone="dark",
                text="<p>We spent a year on this. Today it is yours.</p>",
                button="See it",
            ),
            b("picture", alt="The new product"),
            b(
                "text",
                text="<p><strong>Why you will like it</strong></p><ul><li>The first good reason</li><li>The second good reason</li><li>The third good reason</li></ul>",
                align="left",
            ),
            b("video", title="Watch it in action"),
            b("button", button="Order now"),
        ],
    )


def _welcome():
    return (
        "Welcome to {{company}}, {{first_name|friend}}",
        "Good to have you here.",
        [
            b("header"),
            b(
                "hero",
                title="Welcome, {{first_name|friend}}",
                text="<p>Thank you for joining us.</p>",
                button="Start here",
            ),
            b(
                "text",
                text="<p>What you can expect from us:</p><ul><li>New arrivals before anyone else</li><li>Offers only for subscribers</li><li>No more than one email a week</li></ul>",
                align="left",
            ),
            b("coupon", title="A small gift for your first order", code="WELCOME10"),
            b("social", items=[{"name": "Facebook"}, {"name": "Instagram"}]),
        ],
    )


def _event():
    return (
        "You’re invited",
        "Save the date and your seat.",
        [
            b("header", tone="dark"),
            b(
                "hero",
                title="You’re invited",
                tone="dark",
                text="<p>An evening with {{company}}, and with you.</p>",
                button="Save my seat",
            ),
            b(
                "text",
                text="<p><strong>When</strong><br>Friday, 7:00 pm</p><p><strong>Where</strong><br>The address of the venue</p><p><strong>What</strong><br>Good talks, good food and a tour.</p>",
            ),
            b("countdown", title="Doors open in", ends=_later(14)),
            b("button", button="I’m coming"),
        ],
    )


def _order():
    return (
        "Your order is on its way",
        "Here is what happens next.",
        [
            b("header"),
            b(
                "hero",
                title="Your order is on its way",
                tone="white",
                text="<p>It should reach you in 2 to 3 days.</p>",
                button="Track my order",
            ),
            b(
                "text",
                text=f"{HI}<p>We have packed your order and handed it to the courier.</p>",
                align="left",
            ),
            b("products", columns="1", items=_items(("What you ordered", "৳ 1,500"), button="")),
            b("divider"),
            b(
                "text",
                text="<p>Something wrong? Reply to this email and we will put it right.</p>",
                align="left",
            ),
        ],
    )


def _cart():
    return (
        "{{first_name|You}}, you left something behind",
        "Your basket is still here.",
        [
            b("header"),
            b(
                "hero",
                title="Still thinking it over?",
                text="<p>We kept your basket for you.</p>",
                button="Back to my basket",
            ),
            b(
                "products",
                items=_items(
                    ("Product one", "৳ 800"), ("Product two", "৳ 1,200"), button="Finish order"
                ),
            ),
            b(
                "text",
                text="<p>Questions about size, delivery or payment? Just reply, we are happy to help.</p>",
            ),
        ],
    )


def _feedback():
    return (
        "How did we do?",
        "Two minutes of your time would help us a lot.",
        [
            b("header"),
            b(
                "hero",
                title="How did we do?",
                tone="white",
                text="<p>Your answer decides what we improve next.</p>",
                button="Give feedback",
            ),
            b(
                "text",
                text=f"{HI}<p>You bought from us recently. Would you tell us how it went? It takes two minutes, and a real person reads every answer.</p>",
                align="left",
            ),
            b("coupon", title="A thank you for your time", code="THANKS5"),
        ],
    )


def _festival():
    return (
        "Warm wishes from {{company}}",
        "Happy days to you and your family.",
        [
            b("header", tone="main"),
            b(
                "hero",
                title="Happy celebrations",
                tone="main",
                text="<p>May these days bring you joy, rest and good company.</p>",
            ),
            b("picture", alt="Festival greeting"),
            b(
                "text",
                text="<p>Dear {{first_name|friend}},</p><p>Thank you for being with us this year. From all of us to you and your family: warm wishes.</p>",
            ),
            b("coupon", title="A festival gift", code="FESTIVE15"),
        ],
    )


def _comeback():
    return (
        "{{first_name|Hello}}, it has been a while",
        "Here is something to come back for.",
        [
            b("header"),
            b(
                "hero",
                title="We miss you",
                tone="dark",
                text="<p>A lot has changed since your last visit.</p>",
                button="See what’s new",
            ),
            b(
                "products",
                items=_items(("New since then", "৳ 900"), ("People love this", "৳ 1,100")),
            ),
            b("coupon", title="Come back and save", code="HELLO15"),
            b(
                "text",
                text="<p>Don’t want these emails? You can unsubscribe below, no hard feelings.</p>",
            ),
        ],
    )


def _news():
    return (
        "An important update from {{company}}",
        "What changes, and what it means for you.",
        [
            b("header"),
            b(
                "text",
                text=f"{HI}<p>We have news to share.</p><p><strong>What changes</strong></p><p>Explain it in one or two plain sentences.</p><p><strong>What it means for you</strong></p><p>Say what they need to do, or that they need to do nothing.</p>",
                align="left",
            ),
            b("button", button="Read more", align="left"),
        ],
    )


def _plain():
    return (
        "A quick note",
        "",
        [
            b(
                "text",
                text=f"{HI}<p>Write to one person, the way you would by hand. Short works best.</p><p>Regards,<br>Your name</p>",
                align="left",
            ),
        ],
    )


STARTERS = {
    K.NEWSLETTER: ("Stories and updates, sent regularly.", _newsletter),
    K.OFFER: ("A discount with a code and a deadline.", _offer),
    K.LAUNCH: ("Show something new for the first time.", _launch),
    K.WELCOME: ("The first email a new subscriber gets.", _welcome),
    K.EVENT: ("Invite people, with date and place.", _event),
    K.ORDER: ("Tell a buyer where their order is.", _order),
    K.CART: ("Remind people what they left behind.", _cart),
    K.FEEDBACK: ("Ask buyers how it went.", _feedback),
    K.FESTIVAL: ("Eid, Puja, Boishakh or New Year wishes.", _festival),
    K.COMEBACK: ("Win back people who went quiet.", _comeback),
    K.NEWS: ("One important message, clearly said.", _news),
    K.PLAIN: ("Looks like a personal letter.", _plain),
}


def starter(kind):
    """(subject, preheader, design)"""
    subject, preheader, blocks = STARTERS[kind][1]()
    style = "plain" if kind == K.PLAIN else "card"
    design = {"settings": {"style": style, "accent": "", "back": ""}, "blocks": blocks}
    design["blocks"].append(b("footer"))
    return subject, preheader, design
