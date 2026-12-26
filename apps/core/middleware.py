from django.conf import settings

from .tenancy import company_context


class CompanyMiddleware:
    """Runs each request as the signed-in user's company.

    Visitors, root, and users of an inactive company get no company, so company data is
    empty for them.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        company = None
        if request.user.is_authenticated:
            company = request.user.company
            if company is not None and not company.is_active:
                company = None
        request.company = company
        with company_context(company):
            return self.get_response(request)


CDN = "https://cdn.jsdelivr.net/npm/"
SCRIPTS = (
    "jquery@3.7.1/dist/jquery.min.js",
    "datatables.net@2.1.8/js/dataTables.min.js",
    "select2@4.1.0-rc.0/dist/js/select2.min.js",
    "flatpickr@4.6.13/dist/flatpickr.min.js",
    "fullcalendar@6.1.15/index.global.min.js",
    "sortablejs@1.15.3/Sortable.min.js",
)


class SafetyHeadersMiddleware:
    """Tells the browser what our pages may do. If somebody ever got a script into a page, it
    still would not run. Whole addresses, because the script host also carries everyone else's."""

    def __init__(self, get_response):
        self.get_response = get_response
        scripts = " ".join(CDN + path for path in SCRIPTS)
        self.policy = "; ".join(
            (
                "default-src 'self'",
                f"script-src 'self' {scripts}",
                f"style-src 'self' 'unsafe-inline' {CDN} https://fonts.googleapis.com",
                "font-src 'self' data: https://fonts.gstatic.com",
                "img-src 'self' data: http: https:",  # emails may show pictures from anywhere
                "object-src 'none'",
                "base-uri 'self'",
                "frame-ancestors 'self'",
                # Paying starts with a form of ours and goes on at the gateway.
                f"form-action 'self' https://*.sslcommerz.com {settings.SSLCOMMERZ_TEST} "
                f"{settings.SSLCOMMERZ_LIVE}",
            )
        )

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault("Content-Security-Policy", self.policy)
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), geolocation=(), microphone=(), payment=()"
        )
        return response
