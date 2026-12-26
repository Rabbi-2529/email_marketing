"""Root's own API: companies and their packages. The keys are separate from company keys."""

import logging

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework import serializers
from rest_framework.response import Response

from apps.accounts.services import send_invitation
from apps.api.base import RootEndpoint
from apps.billing import services
from apps.billing.access import access_for
from apps.billing.models import Package
from apps.billing.usage import usage_table
from apps.companies.models import Company

from . import forms
from .services import create_company

logger = logging.getLogger(__name__)


class PackageShown(serializers.ModelSerializer):
    class Meta:
        model = Package
        fields = ["id", "name", "price", "status"]


class CompanyShown(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    state = serializers.CharField()
    package = serializers.CharField(allow_null=True)
    ends_on = serializers.DateField(allow_null=True)
    created_at = serializers.DateTimeField()


def show(company):
    access = access_for(company)
    plan = access.subscription
    return CompanyShown(
        {
            "id": company.pk,
            "name": company.name,
            "state": access.state,
            "package": plan.package.name if plan else None,
            "ends_on": plan.ends_on if plan else None,
            "created_at": company.created_at,
        }
    ).data


class PackageInput(serializers.Serializer):
    package = serializers.IntegerField(help_text="Id of a package.")
    is_trial = serializers.BooleanField(default=False)
    ends_on = serializers.DateField(
        required=False, allow_null=True, help_text="Leave out for no end date."
    )


class CompanyInput(PackageInput):
    name = serializers.CharField(max_length=150)
    owner_name = serializers.CharField(max_length=150)
    owner_email = serializers.EmailField(help_text="They get an email to choose a password.")


class Packages(RootEndpoint):
    @extend_schema(operation_id="List packages", tags=["Packages"],
                   responses=PackageShown(many=True))  # fmt: skip
    def get(self, request):
        return self.page(Package.objects.all(), lambda found: PackageShown(found, many=True).data)


def valid(form):
    if not form.is_valid():
        raise serializers.ValidationError(form.errors)
    return form


class Companies(RootEndpoint):
    @extend_schema(operation_id="List companies", tags=["Companies"],
                   responses=CompanyShown(many=True))  # fmt: skip
    def get(self, request):
        return self.page(Company.objects.all(), lambda found: [show(row) for row in found])

    @extend_schema(
        operation_id="Create a company", tags=["Companies"], request=CompanyInput,
        responses={201: CompanyShown},
        examples=[OpenApiExample("one", request_only=True, value={
            "name": "Dhaka Books", "owner_name": "Karim Uddin", "owner_email": "karim@example.com",
            "package": 2, "is_trial": True, "ends_on": "2027-01-31",
        })],
    )  # fmt: skip
    def post(self, request):
        form = valid(forms.CompanyForm(self.read(CompanyInput)))
        company, owner = create_company(form, self.key.by)
        try:
            request.user = self.key.by  # who the invitation says it is from
            send_invitation(request, owner)
        except OSError:
            logger.exception("Invitation email failed for user %s", owner.pk)
        return Response(show(company), 201)


class CompanyUsage(serializers.Serializer):
    company = CompanyShown()
    limits = serializers.ListField(child=serializers.DictField())


class OneCompany(RootEndpoint):
    @extend_schema(operation_id="See a company", tags=["Companies"], responses=CompanyUsage)
    def get(self, request, pk):
        company = get_object_or_404(Company, pk=pk)
        limits = [
            {"name": row["key"], "limit": row["limit"], "used": row["used"]}
            for row in usage_table(company)
        ]
        return Response({"company": show(company), "limits": limits})


class CompanyPackage(RootEndpoint):
    @extend_schema(
        operation_id="Give a package", tags=["Companies"], request=PackageInput,
        responses=CompanyShown, description="Replaces the one they have, from today.",
        examples=[OpenApiExample("one", request_only=True,
                                 value={"package": 2, "ends_on": "2027-12-31"})],
    )  # fmt: skip
    def post(self, request, pk):
        company = get_object_or_404(Company, pk=pk)
        data = valid(forms.GivePackageForm(self.read(PackageInput))).cleaned_data
        services.give_package(
            company, data["package"], is_trial=data["is_trial"], ends_on=data["ends_on"],
            by=self.key.by,
        )  # fmt: skip
        return Response(show(Company.objects.get(pk=pk)))


class SuspendInput(serializers.Serializer):
    suspended = serializers.BooleanField()
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True)


class SuspendCompany(RootEndpoint):
    @extend_schema(
        operation_id="Suspend or reactivate", tags=["Companies"], request=SuspendInput,
        responses=CompanyShown,
        examples=[OpenApiExample("one", request_only=True,
                                 value={"suspended": True, "reason": "Unpaid"})],
    )  # fmt: skip
    @transaction.atomic
    def post(self, request, pk):
        company, data = get_object_or_404(Company, pk=pk), self.read(SuspendInput)
        services.set_suspended(
            company, data["suspended"], reason=data.get("reason", ""), by=self.key.by
        )
        return Response(show(Company.objects.get(pk=pk)))
