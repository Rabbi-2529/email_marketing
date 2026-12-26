"""Which company the current code is working for.

`CompanyMiddleware` sets it for web requests. Background jobs and commands must wrap
their work in `company_context(company)`. Code that forgets gets no rows, never another
company's rows.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_company: ContextVar = ContextVar("current_company", default=None)
_bypass: ContextVar = ContextVar("company_bypass", default=False)


class CompanyMissingError(RuntimeError):
    """Company data was written with no active company."""


class CrossCompanyError(RuntimeError):
    """One company's code tried to write to, or link to, another company's data."""


def get_current_company():
    return _company.get()


def is_bypassed():
    return _bypass.get()


@contextmanager
def company_context(company):
    """Work as `company`. Ends any bypass, so root code can safely step into a company."""
    company_token = _company.set(company)
    bypass_token = _bypass.set(False)
    try:
        yield company
    finally:
        _bypass.reset(bypass_token)
        _company.reset(company_token)


@contextmanager
def bypass_company():
    """See every company's rows. For the root console only; a test enforces that."""
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)
