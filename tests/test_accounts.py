from django.contrib.auth import authenticate, get_user_model
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from apps.companies.models import Company
from apps.core.middleware import CompanyMiddleware
from apps.core.tenancy import bypass_company, company_context, get_current_company

User = get_user_model()


class UserTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = Company.objects.create(name="A", slug="a")
        cls.b = Company.objects.create(name="B", slug="b")
        cls.root = User.objects.create_superuser("Root@Example.com", "pw")
        cls.user_a = User.objects.create_user("a@example.com", "pw", company=cls.a, role="owner")
        cls.user_b = User.objects.create_user("b@example.com", "pw", company=cls.b, role="owner")

    def run_as(self, user):
        """What company does a view see for this user?"""
        request = RequestFactory().get("/")
        request.user = user
        seen = []

        def view(req):
            seen.append(get_current_company())
            return HttpResponse()

        CompanyMiddleware(view)(request)
        self.assertIsNone(get_current_company())
        return seen[0]

    def test_email_login_ignores_case(self):
        self.assertEqual(authenticate(username="ROOT@example.com", password="pw"), self.root)

    def test_same_email_in_other_case_is_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user("A@Example.com", "pw", company=self.b, role="owner")

    def test_database_refuses_mixed_up_users(self):
        for bad in (
            {"company": None},
            {"company": None, "role": "owner"},
            {"company": None, "is_root": True, "role": "owner"},
            {"company": self.a, "is_root": True},
            {"company": self.a, "role": "owner", "is_superuser": True},
            {"company": self.a, "role": ""},
            {"company": self.a, "role": "boss"},
        ):
            with self.subTest(bad), self.assertRaises(IntegrityError), transaction.atomic():
                User(email="x@example.com", **bad).save()

    def test_members_shows_only_colleagues(self):
        self.assertEqual(User.members.count(), 0)
        with company_context(self.a):
            self.assertEqual(list(User.members.all()), [self.user_a])
        with bypass_company():
            self.assertEqual(User.members.count(), 3)

    def test_middleware_picks_the_users_company(self):
        self.assertEqual(self.run_as(self.user_a), self.a)
        self.assertEqual(self.run_as(self.user_b), self.b)
        self.assertIsNone(self.run_as(self.root))

    def test_inactive_company_gets_no_data(self):
        self.a.is_active = False
        self.a.save()
        self.user_a.refresh_from_db()
        self.assertIsNone(self.run_as(self.user_a))
