import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from .members import FAMILY_GROUP
from .models import AuditEvent, Category, FamilyMember, IncomeType, Operation, PaymentMethod, PaymentTransfer, Plan, PlanRule


DAY = date(2026, 12, 8)


class PaymentBalanceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group, _ = Group.objects.get_or_create(name=FAMILY_GROUP)
        users = get_user_model().objects
        cls.admin = users.create_user(username="balances-admin")
        cls.viewer = users.create_user(username="balances-viewer")
        group.user_set.add(cls.admin, cls.viewer)
        FamilyMember.objects.create(user=cls.admin, role=FamilyMember.Role.ADMIN)
        FamilyMember.objects.create(user=cls.viewer, role=FamilyMember.Role.VIEWER)
        cls.debit = PaymentMethod.objects.create(name="Семейная дебетовая карта", kind=PaymentMethod.Kind.DEBIT)
        cls.credit = PaymentMethod.objects.create(name="Семейная кредитная карта", kind=PaymentMethod.Kind.CREDIT)
        cls.category = Category.objects.get(parent__name="Продукты", name="Пятёрочка")
        cls.salary = IncomeType.objects.get(name="Зарплата")

    def setUp(self):
        self.client.force_login(self.admin)
        clock = patch("ledger.balance_views.timezone.localdate", return_value=DAY)
        clock.start()
        self.addCleanup(clock.stop)
        self.dashboard = reverse("ledger:balances")

    def balance_form(self, method, amount, **values):
        url = reverse("ledger:balance-set", args=[method.pk])
        initial = self.client.get(url).context["form"].initial
        return url, {
            "revision": initial["revision"], "submission_id": initial["submission_id"], "amount": amount, **values,
        }

    def set_balance(self, method, amount, **values):
        url, fields = self.balance_form(method, amount, **values)
        self.assertRedirects(self.client.post(url, fields), self.dashboard, fetch_redirect_response=False)

    def readings(self):
        context = self.client.get(self.dashboard).context
        return {row["method"].pk: row for group in context["groups"] for row in group["rows"]}

    def test_calibration_counts_current_amount_once_and_applies_actual_movements(self):
        for day in (DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)):
            Operation.objects.create(date=day, amount="100", category=self.category, payment_method=self.credit)
        rule = PlanRule.objects.create(
            plan=Plan.objects.create(), title="Плановая покупка", kind=Operation.Kind.EXPENSE,
            amount="120", category=self.category, payment_method=self.credit, start_date=DAY, frequency="once",
        )
        self.assertFalse(self.readings()[self.credit.pk]["tracked"])
        self.set_balance(self.debit, "2000")
        self.set_balance(self.credit, "500", credit_limit="1000")
        self.assertEqual(self.readings()[self.credit.pk]["available"], Decimal("500"))

        confirm = reverse("ledger:plan-confirm", args=[rule.pk, DAY.isoformat()])
        self.assertRedirects(self.client.post(confirm, {
            "date": DAY.isoformat(), "amount": "120", "category": self.category.pk,
            "payment_method": self.credit.pk, "submission_id": uuid.uuid4(),
        }), f"/?date={DAY}", fetch_redirect_response=False)
        self.assertEqual(self.readings()[self.credit.pk]["debt"], Decimal("620"))
        purchase = Operation.objects.get(amount="120")
        refund = reverse("ledger:refund-purchase", args=[purchase.pk])
        self.assertRedirects(self.client.post(refund, {
            "amount": "20", "category": self.category.pk, "payment_method": self.credit.pk, "submission_id": uuid.uuid4(),
        }), f"/?date={DAY}", fetch_redirect_response=False)

        for amount, method_id in (("300,12", self.debit.pk), ("75", "")):
            self.assertRedirects(self.client.post(reverse("ledger:income-create"), {
                "date": DAY.isoformat(), "amount": amount, "income_type": self.salary.pk,
                "payment_method": method_id, "submission_id": uuid.uuid4(),
            }), f"/?date={DAY}", fetch_redirect_response=False)
        readings = self.readings()
        self.assertEqual(readings[self.credit.pk]["available"], Decimal("400"))
        self.assertEqual(readings[self.credit.pk]["debt"], Decimal("600"))
        self.assertEqual(readings[self.debit.pk]["available"], Decimal("2300.12"))

    def test_repaying_a_card_updates_both_balances_and_supports_corrections(self):
        self.set_balance(self.debit, "2000")
        self.set_balance(self.credit, "500", credit_limit="1000")
        fields = {"date": DAY.isoformat(), "source": self.debit.pk, "destination": self.credit.pk, "amount": "300"}
        transfer_url = reverse("ledger:transfer-create")
        self.assertEqual(
            self.client.get(transfer_url, {"to": self.credit.pk}).context["form"].initial["destination"], str(self.credit.pk),
        )
        duplicate = {**fields, "submission_id": uuid.uuid4()}
        for _ in range(2):
            self.assertRedirects(self.client.post(transfer_url, duplicate), self.dashboard, fetch_redirect_response=False)
        readings = self.readings()
        self.assertEqual(readings[self.debit.pk]["available"], Decimal("1700"))
        self.assertEqual(readings[self.credit.pk]["available"], Decimal("800"))
        self.assertEqual(readings[self.credit.pk]["debt"], Decimal("200"))
        totals = self.client.get(reverse("ledger:report")).context["totals"]
        self.assertEqual((totals["income"], totals["expenses"]), (Decimal("0"), Decimal("0")))

        transfer = PaymentTransfer.objects.get()
        edit = reverse("ledger:transfer-edit", args=[transfer.pk])
        self.assertRedirects(self.client.post(edit, {**fields, "amount": "150", "version": 1}), self.dashboard)
        conflict = self.client.post(edit, {**fields, "amount": "350", "version": 1})
        self.assertContains(conflict, "Другой участник изменил перевод", status_code=409)
        self.assertEqual(conflict.context["form"]["amount"].value(), "350")
        self.assertEqual(self.readings()[self.credit.pk]["debt"], Decimal("350"))

        remove = reverse("ledger:transfer-delete", args=[transfer.pk])
        close_day = reverse("ledger:day-status")
        self.client.post(close_day, {"date": DAY.isoformat(), "action": "close"})
        self.assertContains(self.client.post(remove, {"version": 2}), "закрыт")
        self.client.post(close_day, {"date": DAY.isoformat(), "action": "open"})
        self.assertRedirects(self.client.post(remove, {"version": 2}), self.dashboard)
        readings = self.readings()
        self.assertEqual(readings[self.debit.pk]["available"], Decimal("2000"))
        self.assertEqual(readings[self.credit.pk]["debt"], Decimal("500"))
        self.assertEqual(AuditEvent.objects.filter(action=AuditEvent.Action.TRANSFER_CREATED).count(), 1)

    def test_calibration_retry_and_view_only_permissions(self):
        url, fields = self.balance_form(self.credit, "1300", credit_limit="1000")
        for _ in range(2):
            self.assertRedirects(self.client.post(url, fields), self.dashboard, fetch_redirect_response=False)
        self.assertEqual(AuditEvent.objects.filter(action=AuditEvent.Action.BALANCE_SET).count(), 1)
        stale = self.client.post(url, {**fields, "amount": "900", "submission_id": uuid.uuid4()})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.context["form"]["amount"].value(), "900")
        self.client.force_login(self.viewer)
        dashboard = self.client.get(self.dashboard)
        self.assertContains(dashboard, "Доступный кредит")
        self.assertEqual(dashboard.context["own_total"], Decimal("300"))
        self.assertEqual(dashboard.context["credit_total"], Decimal("1000"))
        self.assertEqual(self.client.post(url, fields).status_code, 403)
        self.assertEqual(self.client.get(reverse("ledger:transfer-create")).status_code, 403)
