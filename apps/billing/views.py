from django.shortcuts import render

from .models import FEATURES, Payment
from .usage import access_for, usage_table


def home(request):
    access = access_for(request.company)
    return render(
        request,
        "billing/home.html",
        {
            "usage": usage_table(request.company),
            "features": [(label, access.has(key)) for key, label in FEATURES.items()],
            "payments": Payment.objects.filter(voided_at=None).select_related("package")[:24],
        },
    )
