from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.core.tenancy import company_context

from . import checkouts, gateway
from .forms import PayForm
from .models import FEATURES, Checkout, Payment, PaymentSetup
from .services import quote
from .usage import access_for, usage_table

Status = Checkout.Status


def home(request):
    access = access_for(request.company)
    setup = PaymentSetup.current()
    current = access.subscription.package_id if access.subscription else None
    context = {
        "usage": usage_table(request.company),
        "features": [(label, access.has(key)) for key, label in FEATURES.items()],
        "payments": Payment.objects.filter(voided_at=None).select_related("package")[:24],
        "waiting": Checkout.objects.filter(status=Status.CHECK).select_related("package"),
        "packages": checkouts.for_sale_to(request.company),
        "current": current,
        "can_pay": setup.is_online or setup.manual,
    }
    return render(request, "billing/home.html", context)


def pay(request, pk):
    package = get_object_or_404(checkouts.for_sale_to(request.company), pk=pk)
    setup = PaymentSetup.current()
    if not (setup.is_online or setup.manual):
        messages.info(request, "Online payment is not set up yet. Please contact support.")
        return redirect("billing:home")
    form = PayForm(request.POST or None, setup=setup)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        if data["way"] == "manual":
            checkouts.open_checkout(
                request.company, package, request.user, data["method"],
                reference=data["reference"].strip(), status=Status.CHECK,
            )  # fmt: skip
            messages.success(
                request, "Thank you. We check your payment, and then your package goes on."
            )
            return redirect("billing:home")
        checkout = checkouts.open_checkout(
            request.company, package, request.user, Payment.Method.ONLINE
        )
        try:
            address = gateway.start(
                setup, checkout, name=str(request.user), email=request.user.email,
                phone=data["phone"],
            )  # fmt: skip
        except gateway.GatewayError as error:
            checkouts.refuse(request.company, checkout, str(error))
            form.add_error(None, str(error))
        else:
            return redirect(address)
    start, end = quote(request.company, package)
    context = {"form": form, "package": package, "setup": setup, "start": start, "end": end}
    subscription = access_for(request.company).subscription
    context["moves"] = subscription and subscription.package_id != package.pk
    return render(request, "billing/pay.html", context)


def _ask(number):
    company = checkouts.company_of(number)
    checkout = checkouts.ask_gateway(company, number) if company else None
    if checkout is None:
        raise Http404
    return company, checkout


@csrf_exempt  # the gateway's page sends the customer back with a form of its own
def back(request, number):
    """Paid, failed or cancelled: we ask the gateway which. The browser brings no login here,
    because it comes from another site, so the answer is shown one page further."""
    try:
        _ask(number)
    except gateway.GatewayError:
        pass  # the next page says that it is being checked
    return redirect("billing:result", number)


@csrf_exempt
@require_POST
def notice(request, number):
    """The gateway's own server tells us. Its words are not trusted, only our question is."""
    try:
        _, checkout = _ask(number)
    except gateway.GatewayError:
        return HttpResponse("Try again", status=503)
    return HttpResponse(checkout.status)


def result(request, number):
    with company_context(request.company):
        checkout = get_object_or_404(Checkout, number=number)
    if checkout.status == Status.PAID:
        messages.success(request, "Payment received, thank you. Your package is active.")
    elif checkout.status == Status.CHECK:
        messages.info(request, "We received your payment and are checking it.")
    else:
        messages.warning(
            request,
            "The payment did not go through. If you did pay, it shows up here in a few minutes.",
        )
    return redirect("billing:home")
