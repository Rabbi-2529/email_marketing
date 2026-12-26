from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from .forms import BrandingForm, ThemeForm
from .models import Branding
from .palettes import PALETTES
from .services import get_branding


def edit(request):
    branding = get_branding(request.company)
    old_logo = branding.logo.name
    form = BrandingForm(request.POST or None, request.FILES or None, instance=branding)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            saved = form.save()
            if old_logo and old_logo != saved.logo.name:
                storage = saved.logo.storage
                transaction.on_commit(lambda: storage.delete(old_logo))
        messages.success(request, "Branding saved.")
        return redirect("branding:edit")
    return render(
        request,
        "branding/edit.html",
        {"form": form, "palettes": PALETTES, "has_logo": bool(old_logo)},
    )


@require_GET
def preview(request):
    """The stylesheet for choices that are not saved yet."""
    form = ThemeForm(request.GET, instance=Branding(company=request.company))
    if not form.is_valid():
        errors = [
            f"{form.fields[name].label}: {text}"
            for name, texts in form.errors.items()
            for text in texts
        ]
        return JsonResponse({"errors": errors}, status=400)
    look = form.save(commit=False)
    return JsonResponse({"css": look.css, "font_url": look.font_url})
