from .models import EmailTemplate
from .services import Draft
from .starters import starter


def add_demo_emails(company):
    if EmailTemplate.objects.exists():
        return
    for kind in ("newsletter", "offer", "event"):
        subject, preheader, design = starter(kind)
        draft = Draft(company, design, subject, preheader)
        EmailTemplate.objects.create(
            name=f"Example: {EmailTemplate(kind=kind).get_kind_display().lower()}",
            kind=kind,
            subject=draft.subject,
            preheader=draft.preheader,
            design=draft.design,
        )
