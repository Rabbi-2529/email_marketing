"""Example contacts for local testing."""

from datetime import timedelta

from django.utils import timezone

from .models import Contact, ContactList, ListMember, Segment, Suppression, Tag, TagMember
from .services import add_field, block, join

FIRST = "Nadia Rahim Farhan Sadia Imran Tania Kamal Rumana Shafiq Mitu Arif Lamia".split()
LAST = "Ahmed Khan Hossain Akter Islam Chowdhury Rahman Sultana Karim Das".split()
CITIES = ["Dhaka", "Chattogram", "Sylhet", "Khulna", "Rajshahi"]


def add_demo_contacts(count=240):
    """Fills the company in use. Does nothing if it has contacts already."""
    if Contact.objects.exists():
        return
    for label, kind in (("City", "text"), ("Total spent", "number"), ("Birthday", "date")):
        add_field(label, kind)
    today = timezone.localdate()
    people = []
    for n in range(count):
        first, last = FIRST[n % len(FIRST)], LAST[(n * 7) % len(LAST)]
        data = {
            "city": CITIES[n % 5],
            "total_spent": n * 137 % 9000,
            "birthday": (today - timedelta(days=9000 + n * 31)).isoformat(),
        }
        people.append(
            Contact(
                email=f"{first}.{last}{n}@example.com".lower(),
                first_name=first,
                last_name=last,
                phone=f"0170000{n:04d}",
                data=data,
            )
        )
    Contact.objects.bulk_create(people)
    ids = list(Contact.objects.order_by("pk").values_list("pk", flat=True))
    for model, member, name, chosen in (
        (ContactList, ListMember, "Newsletter", ids),
        (ContactList, ListMember, "Shop customers", ids[::3]),
        (Tag, TagMember, "VIP", ids[::10]),
        (Tag, TagMember, "Eid offer", ids[::4]),
    ):
        join(member, chosen, [model.objects.create(name=name).pk])
    Segment.objects.create(
        name="Big spenders in Dhaka",
        rules=[
            {"field": "data.city", "op": "is", "value": "Dhaka"},
            {"field": "data.total_spent", "op": "above", "value": 5000},
        ],
    )
    reasons = Suppression.Reason
    block([people[4].email, people[17].email], reasons.UNSUBSCRIBED)
    block([people[9].email], reasons.BOUNCED)
    block([people[30].email], reasons.COMPLAINED)
