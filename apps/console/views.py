from django.db.models import Count, Q
from django.shortcuts import render

from apps.accounts.models import User
from apps.companies.models import Company


def home(request):
    counts = dict(
        User.objects.filter(is_root=False).values_list("company").annotate(n=Count("pk")).order_by()
    )
    companies = list(Company.objects.order_by("-created_at")[:10])
    for company in companies:
        company.user_count = counts.get(company.pk, 0)
    totals = Company.objects.aggregate(
        all=Count("pk"), active=Count("pk", filter=Q(is_active=True))
    )
    return render(
        request,
        "console/home.html",
        {"companies": companies, "totals": totals, "user_total": sum(counts.values())},
    )
