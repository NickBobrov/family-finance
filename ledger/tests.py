import uuid
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse

from .members import FAMILY_GROUP
from .models import Category, FamilyMember, Operation, PaymentMethod


class FirstMemberTests(TestCase):
    def test_setup_creates_initial_member_and_rejects_reuse(self):
        password = "Local-Test-42-pine-forest"
        with (
            patch("builtins.input", return_value="first-member"),
            patch("ledger.management.commands.create_first_member.getpass", return_value=password),
        ):
            call_command("create_first_member", stdout=StringIO())
        group = Group.objects.get(name=FAMILY_GROUP)
        self.assertEqual(group.user_set.get().username, "first-member")

        with (
            patch("builtins.input", return_value="second-member"),
            patch("ledger.management.commands.create_first_member.getpass", return_value=password),
            self.assertRaises(CommandError),
        ):
            call_command("create_first_member", stdout=StringIO())
        self.assertEqual(group.user_set.count(), 1)


class BudgetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=FAMILY_GROUP)
        users = get_user_model().objects
        cls.first = users.create_user(username="first")
        cls.second = users.create_user(username="second")
        cls.outside = users.create_user(username="outside")
        group.user_set.add(cls.first, cls.second)
        FamilyMember.objects.bulk_create([FamilyMember(user=member, role=FamilyMember.Role.ADMIN) for member in (cls.first, cls.second)])
        cls.category = Category.objects.get(parent__name="Продукты", name="Пятёрочка")
        cls.payment_method = PaymentMethod.objects.get(name="Наличные RUB")

    def setUp(self):
        self.client.force_login(self.first)
        self.second_client = Client()
        self.second_client.force_login(self.second)

    def expense_fields(self, **overrides):
        fields = {
            "date": "2026-11-15",
            "amount": "1250,45",
            "category": self.category.pk,
            "payment_method": self.payment_method.pk,
            "comment": "Покупки",
        }
        fields.update(overrides)
        return fields

    def create_expense(self, **overrides):
        self.client.post(
            reverse("ledger:expense-create"),
            self.expense_fields(submission_id=uuid.uuid4(), **overrides),
        )
        return Operation.objects.get()

    def test_guest_and_other_accounts_cannot_open_budget(self):
        url = reverse("ledger:expense-list")
        self.assertRedirects(Client().get(url), f"/login/?next={url}")
        self.client.force_login(self.outside)
        self.assertContains(self.client.get(url), "нет доступа", status_code=403)
        response = self.client.post(reverse("ledger:member-create"), {"username": "intruder"})
        self.assertEqual(response.status_code, 403)

    def test_access_revocation_takes_effect_in_open_session(self):
        url = reverse("ledger:expense-list")
        self.assertEqual(self.second_client.get(url).status_code, 200)
        self.second.groups.clear()
        self.assertEqual(self.second_client.get(url).status_code, 403)

    def test_administrator_can_create_another_administrator(self):
        password = "Local-Test-42-pine-forest"
        response = self.client.post(
            reverse("ledger:member-create"),
            {"username": "newmember", "password1": password, "password2": password, "role": FamilyMember.Role.ADMIN},
        )
        self.assertRedirects(response, reverse("ledger:members"))
        user = get_user_model().objects.get(username="newmember")
        self.assertFalse(user.is_superuser)
        new_client = Client()
        response = new_client.post(reverse("login"), {"username": user.username, "password": password})
        self.assertRedirects(response, reverse("ledger:expense-list"))
        self.assertEqual(new_client.get(reverse("ledger:member-create")).status_code, 200)

    def test_category_and_payment_method_are_required(self):
        for field in ("category", "payment_method"):
            with self.subTest(field=field):
                response = self.client.post(
                    reverse("ledger:expense-create"),
                    self.expense_fields(submission_id=uuid.uuid4(), **{field: ""}),
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["form"].errors)
                self.assertContains(response, "1250,45")
        self.assertFalse(Operation.objects.exists())

    def test_price_is_exact_and_resubmission_creates_a_single_expense(self):
        data = self.expense_fields(submission_id=uuid.uuid4())
        url = reverse("ledger:expense-create")
        self.assertRedirects(self.client.post(url, data), "/?date=2026-11-15")
        self.assertRedirects(self.client.post(url, data), "/?date=2026-11-15")
        self.assertEqual(Operation.objects.get().amount, Decimal("1250.45"))
        self.client.post(url, {**data, "submission_id": uuid.uuid4()})
        self.assertEqual(Operation.objects.count(), 2)
        self.assertEqual(self.second_client.get("/?date=2026-11-15").context["total"], Decimal("2500.90"))

    def test_members_see_conflict_instead_of_overwriting_expense(self):
        expense = self.create_expense()
        url = reverse("ledger:expense-edit", args=[expense.pk])
        first_form = self.client.get(url).context["form"]
        second_form = self.second_client.get(url).context["form"]

        response = self.client.post(url, self.expense_fields(version=first_form["version"].value(), amount="1200"))
        self.assertRedirects(response, "/?date=2026-11-15")
        response = self.second_client.post(
            url, self.expense_fields(version=second_form["version"].value(), amount="1100")
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.context["latest"].amount, Decimal("1200.00"))
        self.assertEqual(response.context["form"]["amount"].value(), "1100")
        expense.refresh_from_db()
        self.assertEqual(expense.amount, Decimal("1200.00"))

        response = self.second_client.post(
            url,
            self.expense_fields(
                version=response.context["form"]["version"].value(),
                amount="1100",
                date="2026-11-16",
            ),
        )
        self.assertRedirects(response, "/?date=2026-11-16")
        expense.refresh_from_db()
        self.assertEqual(expense.date, date(2026, 11, 16))
        self.assertEqual(expense.amount, Decimal("1100.00"))

    def test_delete_is_confirmed_and_checks_version(self):
        expense = self.create_expense()
        delete_url = reverse("ledger:expense-delete", args=[expense.pk])
        edit_url = reverse("ledger:expense-edit", args=[expense.pk])
        form = self.second_client.get(delete_url).context["form"]
        self.assertTrue(Operation.objects.filter(pk=expense.pk).exists())
        self.client.post(edit_url, self.expense_fields(version=expense.version, amount="950"))
        response = self.second_client.post(delete_url, {"version": form["version"].value()})
        self.assertEqual(response.status_code, 409)
        response = self.second_client.post(
            delete_url, {"version": response.context["form"]["version"].value()}
        )
        self.assertRedirects(response, "/?date=2026-11-15")
        self.assertFalse(Operation.objects.filter(pk=expense.pk).exists())

    def test_card_created_in_catalog_is_available_for_an_expense(self):
        url = reverse("ledger:catalogs")
        response = self.client.post(url, {"name": "Карта для покупок", "kind": PaymentMethod.Kind.DEBIT})
        method = PaymentMethod.objects.get(name="Карта для покупок")
        payments_url = reverse("ledger:catalog-list", args=["payments"])
        self.assertRedirects(response, f"{payments_url}#catalog-item-{method.pk}")
        self.assertEqual(self.create_expense(payment_method=method.pk).payment_method, method)
