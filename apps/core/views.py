from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render


def home(request):
    return render(request, "home.html")


def start(request):
    """Where people land after signing in."""
    return redirect("console:home" if request.user.is_root else "dashboard:home")


def healthz(request):
    """For uptime monitors: is the app up, and can it reach its database?"""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "error"}, status=503)
    return JsonResponse({"status": "ok"})
