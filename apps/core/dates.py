from datetime import date

from django.utils.dateparse import parse_datetime


def parse_day(text):
    try:
        moment = parse_datetime(text or "")
        return moment.date() if moment else date.fromisoformat(text or "")
    except ValueError:
        return None
