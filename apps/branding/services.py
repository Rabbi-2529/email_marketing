from .models import Branding


def get_branding(company):
    """The active company's branding, or unsaved defaults. Root and visitors get defaults."""
    saved = Branding.objects.first() if company is not None else None
    return saved or Branding(company=company)
