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
