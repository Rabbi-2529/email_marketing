from django.test import TestCase

from apps.companies.models import Company
from apps.core.tenancy import (
    CompanyMissingError,
    CrossCompanyError,
    bypass_company,
    company_context,
    get_current_company,
)
from tests.testapp.models import Folder, Item


class IsolationCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = Company.objects.create(name="A", slug="a")
        cls.b = Company.objects.create(name="B", slug="b")
        with company_context(cls.a):
            cls.folder_a = Folder.objects.create(name="a")
            cls.item_a = Item.objects.create(name="a", folder=cls.folder_a)
        with company_context(cls.b):
            cls.folder_b = Folder.objects.create(name="b")
            cls.item_b = Item.objects.create(name="b", folder=cls.folder_b)

    def stored(self, obj):
        return type(obj).all_objects.get(pk=obj.pk)


class ReadTests(IsolationCase):
    def test_company_sees_only_its_rows(self):
        with company_context(self.a):
            self.assertEqual(list(Item.objects.all()), [self.item_a])
            self.assertEqual(Item.objects.count(), 1)
            self.assertFalse(Item.objects.filter(pk=self.item_b.pk).exists())
            with self.assertRaises(Item.DoesNotExist):
                Item.objects.get(pk=self.item_b.pk)

    def test_no_company_sees_nothing(self):
        self.assertEqual(Item.objects.count(), 0)

    def test_reverse_relation_is_scoped(self):
        with company_context(self.a):
            self.assertEqual(self.folder_b.items.count(), 0)
            self.assertEqual(self.folder_a.items.count(), 1)

    def test_bypass_sees_all_and_ends(self):
        with bypass_company():
            self.assertEqual(Item.objects.count(), 2)
            with company_context(self.a):
                self.assertEqual(Item.objects.count(), 1)
            self.assertEqual(Item.objects.count(), 2)
        self.assertEqual(Item.objects.count(), 0)

    def test_context_is_restored_after_an_error(self):
        with self.assertRaises(ValueError), company_context(self.a):
            raise ValueError
        self.assertIsNone(get_current_company())


class WriteTests(IsolationCase):
    def test_save_without_company_fails(self):
        with self.assertRaises(CompanyMissingError):
            Item(name="x").save()
        with self.assertRaises(CompanyMissingError):
            Item(name="x", company=self.a).save()

    def test_new_row_gets_the_active_company(self):
        with company_context(self.a):
            self.assertEqual(Item.objects.create(name="x").company, self.a)

    def test_cannot_change_or_delete_another_companys_row(self):
        with company_context(self.a):
            self.item_b.name = "hacked"
            for write in (self.item_b.save, self.item_b.delete):
                with self.assertRaises(CrossCompanyError):
                    write()
            Item.objects.filter(pk=self.item_b.pk).update(name="hacked")
            Item.objects.filter(pk=self.item_b.pk).delete()
        self.assertEqual(self.stored(self.item_b).name, "b")

    def test_cannot_overwrite_by_primary_key(self):
        with company_context(self.a):
            with self.assertRaises(CrossCompanyError):
                Item(pk=self.item_b.pk, name="hacked").save()
            with self.assertRaises(CrossCompanyError):
                Item(pk=self.item_b.pk, company=self.a).delete()
        self.assertEqual(self.stored(self.item_b).name, "b")

    def test_cannot_move_a_row_between_companies(self):
        with company_context(self.a):
            self.item_a.company = self.b
            with self.assertRaises(CrossCompanyError):
                self.item_a.save()
            with self.assertRaises(CrossCompanyError):
                Item.objects.update(company=self.b)

    def test_cannot_link_to_another_companys_row(self):
        with company_context(self.a):
            with self.assertRaises(CrossCompanyError):
                Item.objects.create(name="x", folder=self.folder_b)
            with self.assertRaises(CrossCompanyError):
                Item.objects.create(name="x", folder_id=str(self.folder_b.pk))
            for link in (
                {"folder": self.folder_b},
                {"folder": self.folder_b.pk},
                {"folder_id": self.folder_b.pk},
            ):
                with self.assertRaises(CrossCompanyError):
                    Item.objects.update(**link)
            Item.objects.update(folder=self.folder_a)
            Item.objects.update(folder=None)

    def test_bulk_create_follows_the_rules(self):
        with self.assertRaises(CompanyMissingError):
            Item.objects.bulk_create([Item(name="x")])
        with company_context(self.a):
            Item.objects.bulk_create([Item(name="x"), Item(name="y", folder=self.folder_a)])
            self.assertEqual(Item.objects.count(), 3)
            for bad in (Item(name="x", company=self.b), Item(name="x", folder=self.folder_b)):
                with self.assertRaises(CrossCompanyError):
                    Item.objects.bulk_create([bad])
            with self.assertRaises(CrossCompanyError):
                Item.objects.bulk_create(
                    [Item(pk=self.item_b.pk, name="hacked")],
                    update_conflicts=True,
                    unique_fields=["id"],
                    update_fields=["name"],
                )
        with company_context(self.b):
            self.assertEqual(Item.objects.count(), 1)

    def test_bulk_update_follows_the_rules(self):
        with company_context(self.a):
            self.item_a.name = "new"
            Item.objects.bulk_update([self.item_a], ["name"])
            self.item_a.folder = self.folder_b
            with self.assertRaises(CrossCompanyError):
                Item.objects.bulk_update([self.item_a], ["folder"])
            with self.assertRaises(CrossCompanyError):
                Item.objects.bulk_update([self.item_b], ["name"])
        self.assertEqual(self.stored(self.item_a).name, "new")

    def test_unscoped_manager_still_guards_writes(self):
        with company_context(self.a), self.assertRaises(CrossCompanyError):
            Item.all_objects.bulk_create([Item(name="x", company=self.b)])

    def test_bypass_needs_an_explicit_company(self):
        with bypass_company():
            with self.assertRaises(CompanyMissingError):
                Item.objects.create(name="x")
            self.assertEqual(Item.objects.create(name="x", company=self.b).company, self.b)

    def test_link_check_costs_one_query_for_many_rows(self):
        with company_context(self.a), self.assertNumQueries(2):
            Item.objects.bulk_create([Item(name=str(n), folder=self.folder_a) for n in range(50)])
