"""Base models. Everything a company owns inherits from `CompanyOwnedModel`."""

from django.db import models

from .tenancy import CompanyMissingError, CrossCompanyError, get_current_company, is_bypassed


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


def _claim(obj):
    """Give a new row the active company, or refuse a row that belongs to another one."""
    if is_bypassed():
        if obj.company_id is None:
            raise CompanyMissingError(f"{type(obj).__name__} needs an explicit company.")
        return
    company = get_current_company()
    if company is None:
        raise CompanyMissingError(
            f"Cannot write {type(obj).__name__} without an active company. "
            "Use apps.core.tenancy.company_context(company)."
        )
    if obj.company_id is None:
        obj.company = company
    elif obj.company_id != company.pk:
        raise CrossCompanyError(f"This {type(obj).__name__} belongs to another company.")


def _check_stored_owner(obj):
    """Refuse a write that would land on a stored row of another company.

    Catches a hand-set primary key, and an object whose company was changed in memory.
    """
    if obj.pk is None:
        return
    owner_id = type(obj).all_objects.filter(pk=obj.pk).values_list("company_id", flat=True).first()
    if owner_id is not None and owner_id != obj.company_id:
        raise CrossCompanyError(f"This {type(obj).__name__} belongs to another company.")


def _company_links(model):
    """Foreign keys on `model` that point at other company-owned models."""
    return [
        f
        for f in model._meta.concrete_fields
        if f.is_relation and issubclass(f.related_model, CompanyOwnedModel)
    ]


def _check_links(model, objs):
    """Refuse links to another company's rows. One query per foreign key, however many rows."""
    for field in _company_links(model):
        wanted = {}
        for obj in objs:
            value = getattr(obj, field.attname)
            if value is not None and not hasattr(value, "resolve_expression"):
                wanted.setdefault(field.target_field.to_python(value), set()).add(obj.company_id)
        if not wanted:
            continue
        key = field.target_field.attname
        values = list(wanted)
        for start in range(0, len(values), 500):
            rows = field.related_model.all_objects.filter(
                **{f"{key}__in": values[start : start + 500]}
            ).values_list(key, "company_id")
            for value, owner_id in rows:
                if wanted[value] != {owner_id}:
                    raise CrossCompanyError(
                        f"{model.__name__}.{field.name} points at another company's data."
                    )


class CompanyQuerySet(models.QuerySet):
    """Applies the write rules to bulk operations, which never call `save()`."""

    def bulk_create(self, objs, *args, **kwargs):
        if kwargs.get("update_conflicts") and not (
            {"company", "company_id"} & set(kwargs.get("unique_fields") or ())
        ):
            raise CrossCompanyError("update_conflicts needs `company` in unique_fields.")
        objs = list(objs)
        for obj in objs:
            _claim(obj)
        _check_links(self.model, objs)
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        objs = tuple(objs)
        for obj in objs:
            _claim(obj)
        _check_links(self.model, objs)
        return super().bulk_update(objs, fields, *args, **kwargs)

    def update(self, **kwargs):
        if "company" in kwargs or "company_id" in kwargs:
            raise CrossCompanyError("Rows cannot be moved to another company.")
        for field in _company_links(self.model):
            value = kwargs.get(field.name, kwargs.get(field.attname))
            if value is None or hasattr(value, "resolve_expression"):
                continue
            owner_id = (
                value.company_id
                if isinstance(value, models.Model)
                else field.related_model.all_objects.filter(**{field.target_field.attname: value})
                .values_list("company_id", flat=True)
                .first()
            )
            if self.exclude(company_id=owner_id).exists():
                raise CrossCompanyError(f"{field.name} points at another company's data.")
        return super().update(**kwargs)

    update.alters_data = True


def scope_to_company(queryset):
    if is_bypassed():
        return queryset
    company = get_current_company()
    if company is None:
        return queryset.none()
    return queryset.filter(company_id=company.pk)


class CompanyManager(models.Manager.from_queryset(CompanyQuerySet)):
    """Only the active company's rows. No active company means no rows."""

    def get_queryset(self):
        return scope_to_company(super().get_queryset())


class CompanyOwnedModel(TimeStampedModel):
    """Base for all company data. Application code uses `objects`.

    `all_objects` reads across companies and is for the root console only. Its writes
    still follow the company rules.
    """

    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE, related_name="+", editable=False
    )

    objects = CompanyManager()
    all_objects = CompanyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        _claim(self)
        _check_stored_owner(self)
        _check_links(type(self), [self])
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        _claim(self)
        _check_stored_owner(self)
        return super().delete(*args, **kwargs)
