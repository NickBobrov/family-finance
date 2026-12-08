import csv
import uuid
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse

from scripts import start_local

from .members import FAMILY_GROUP
from .models import AuditEvent, Category, CategoryLimit, FamilyMember, Operation, PaymentMethod, Plan, PlanOutcome, PlanRule
from .planning import planned_operations


DAY = date(2026, 12, 7)


class ReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=FAMILY_GROUP)
        for role in FamilyMember.Role.values:
            user = get_user_model().objects.create_user(username=role, password="Local-Test-42-pine-forest")
            group.user_set.add(user)
            FamilyMember.objects.create(user=user, role=role)
            setattr(cls, role, user)
        cls.food = Category.objects.get(parent__name="Продукты", name="Пятёрочка")
        cls.cash = PaymentMethod.objects.get(name="Наличные RUB")

    def setUp(self):
        self.client.force_login(self.admin)
        self.editor_client = Client()
        self.editor_client.force_login(self.editor)
        self.viewer_client = Client()
        self.viewer_client.force_login(self.viewer)

    def purchase(self, **overrides):
        return Operation.objects.create(**{
            "date": DAY, "amount": "1000", "category": self.food, "payment_method": self.cash, **overrides,
        })

    def fields(self, **overrides):
        return {"date": DAY.isoformat(), "amount": "1000", "category": self.food.pk,
                "payment_method": self.cash.pk, "submission_id": uuid.uuid4(), **overrides}

    def rule(self, **overrides):
        return PlanRule.objects.create(**{
            "plan": Plan.objects.create(), "title": "План семьи", "kind": Operation.Kind.EXPENSE,
            "category": self.food, "payment_method": self.cash, "amount": "900", "frequency": "monthly",
            "start_date": date(2026, 12, 1), "month_days": [10], **overrides,
        })

    def rule_fields(self, **overrides):
        return {"title": "План семьи", "kind": "expense", "category": self.food.pk,
                "payment_method": self.cash.pk, "amount": "900", "frequency": "monthly",
                "start_date": "2026-12-01", "month_days": "10", **overrides}

    def test_journal_and_csv_share_period_category_and_card_filters(self):
        purchase = self.purchase(comment="+семейная покупка", amount="120.35")
        self.purchase(date=date(2026, 11, 7), comment="Вне периода")
        other = PaymentMethod.objects.create(name="Другая карта", kind="debit")
        self.purchase(payment_method=other, comment="Другое средство")
        query = {"first": "2026-12-01", "last": "2026-12-31", "category": self.food.parent_id, "payment_method": self.cash.pk}
        journal = self.client.get(reverse("ledger:expense-list"), query)
        self.assertEqual(list(journal.context["operations"]), [purchase])
        self.assertEqual(journal.context["totals"]["expenses"], Decimal("120.35"))
        response = self.client.get(reverse("ledger:journal-export"), query)
        rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Сумма, ₽"], "120,35")
        self.assertEqual(rows[0]["Комментарий"], "'+семейная покупка")

    def test_linked_partial_refunds_are_capped_and_recorded_on_the_current_day(self):
        purchase = self.purchase(date=date(2026, 11, 30))
        url = reverse("ledger:refund-purchase", args=[purchase.pk])
        with patch("ledger.journal_views.timezone.localdate", return_value=DAY):
            form = self.client.get(url).context["form"]
            self.assertEqual(form.initial["category"], self.food.pk)
            self.assertEqual(form.initial["payment_method"], self.cash.pk)
            fields = self.fields(amount="400", date="2026-11-30")
            self.assertRedirects(self.client.post(url, fields), "/?date=2026-12-07")
            self.assertRedirects(self.client.post(url, fields), "/?date=2026-12-07")
            exceeded = self.client.post(url, self.fields(amount="601"))
            self.assertIn("amount", exceeded.context["form"].errors)
        self.assertEqual(list(purchase.refunds.values_list("date", "amount")), [(DAY, Decimal("400"))])
        original_day = self.client.get(reverse("ledger:expense-list"), {"date": purchase.date.isoformat()})
        self.assertContains(original_day, "Возвраты по покупке")

    def test_closed_day_prevents_writes_and_history_records_the_correction(self):
        purchase = self.purchase()
        pk = purchase.pk
        day_url = reverse("ledger:day-status")
        edit_url = reverse("ledger:expense-edit", args=[pk])
        delete_url = reverse("ledger:expense-delete", args=[pk])
        self.assertEqual(self.editor_client.post(day_url, {"date": DAY, "action": "close"}).status_code, 403)
        self.assertEqual(self.client.post(day_url, {"date": DAY, "action": "close"}).status_code, 302)
        blocked = self.editor_client.post(edit_url, self.fields(date="2026-12-08", amount="850", version=1))
        self.assertContains(blocked, "День 07.12.2026 закрыт")
        self.assertContains(self.editor_client.post(delete_url, {"version": 1}), "День 07.12.2026 закрыт")
        self.assertContains(self.editor_client.post(reverse("ledger:expense-create"), self.fields()), "День 07.12.2026 закрыт")
        rule = self.rule()
        confirm_url = reverse("ledger:plan-confirm", args=[rule.pk, "2026-12-10"])
        self.assertContains(self.editor_client.post(confirm_url, self.fields()), "День 07.12.2026 закрыт")
        self.assertFalse(PlanOutcome.objects.filter(plan=rule.plan).exists())
        self.assertEqual(self.client.post(day_url, {"date": DAY, "action": "open"}).status_code, 302)
        self.assertEqual(self.editor_client.post(edit_url, self.fields(amount="850", version=1)).status_code, 302)
        self.assertEqual(self.editor_client.post(delete_url, {"version": 2}).status_code, 302)
        changed = AuditEvent.objects.get(operation_id=pk, action=AuditEvent.Action.OPERATION_UPDATED)
        self.assertEqual(changed.actor, self.editor)
        self.assertEqual(changed.before["Сумма"], "1000.00 ₽")
        self.assertEqual(changed.after["Сумма"], "850.00 ₽")
        self.assertTrue(AuditEvent.objects.filter(operation_id=pk, action=AuditEvent.Action.OPERATION_DELETED).exists())
        history = self.viewer_client.get(reverse("ledger:history"), {"date": DAY.isoformat()})
        self.assertContains(history, "Закрытие дня")
        self.assertContains(history, "Открытие дня")
        self.assertContains(history, "Удаление операции")

    def test_viewer_reads_and_editor_writes_while_only_admin_manages_access(self):
        self.assertContains(self.viewer_client.get(reverse("ledger:expense-list")), "Скачать CSV")
        self.assertNotContains(self.viewer_client.get(reverse("ledger:expense-list")), "Добавить расход")
        for name in ("expense-create", "plan-create", "limit-create", "member-create"):
            self.assertEqual(self.viewer_client.get(reverse("ledger:" + name)).status_code, 403)
        self.assertEqual(self.viewer_client.post(reverse("ledger:catalog-inline-create", args=["incomes"]), {"name": "Тест"}).status_code, 403)
        self.assertEqual(self.editor_client.post(reverse("ledger:expense-create"), self.fields()).status_code, 302)
        self.assertEqual(self.editor_client.get(reverse("ledger:members")).status_code, 403)
        self.assertContains(self.client.get(reverse("ledger:members")), "Восстановить пароль")

    def test_password_reset_revokes_old_session_and_last_admin_access_is_protected(self):
        access_url = reverse("ledger:member-access", args=[self.admin.budget_membership.pk])
        response = self.client.post(access_url, {"role": "editor", "active": "on", "previous_role": "admin", "previous_active": "True"})
        self.assertContains(response, "должен остаться хотя бы один администратор")
        password = "New-Local-Test-42-maple-tree"
        url = reverse("ledger:member-password", args=[self.editor.budget_membership.pk])
        self.assertRedirects(self.client.post(url, {"new_password1": password, "new_password2": password}), reverse("ledger:members"))
        self.assertRedirects(self.editor_client.get(reverse("ledger:expense-list")), "/login/?next=/")
        self.assertTrue(self.editor_client.login(username="editor", password=password))
        event = AuditEvent.objects.get(action=AuditEvent.Action.PASSWORD_CHANGED)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.after, {})

    def test_stale_rule_keeps_the_draft_and_an_already_confirmed_monthly_slot(self):
        rule = self.rule()
        confirm_url = reverse("ledger:plan-confirm", args=[rule.pk, "2026-12-10"])
        self.assertEqual(self.client.post(confirm_url, self.fields()).status_code, 302)
        edit_url = reverse("ledger:plan-edit", args=[rule.pk])
        with patch("ledger.plan_views.timezone.localdate", return_value=DAY):
            result = self.client.post(edit_url, self.rule_fields(title="Новая дата", month_days="11"))
            self.assertEqual(result.status_code, 302)
            stale = self.editor_client.post(edit_url, self.rule_fields(title="Черновик редактора"))
        self.assertContains(stale, "Новая дата", status_code=409)
        self.assertContains(stale, "Черновик редактора", status_code=409)
        self.assertEqual(planned_operations(DAY, date(2026, 12, 31)), [])
        self.assertEqual([item.slot for item in planned_operations(date(2027, 1, 1), date(2027, 1, 31))], ["2027-01-11"])
        self.assertEqual(Operation.objects.count(), 1)

    def test_moving_one_slot_preserves_other_occurrences_and_allows_its_hidden_card(self):
        rule = self.rule()
        move_url = reverse("ledger:plan-reschedule", args=[rule.pk, "2026-12-10"])
        self.assertEqual(self.editor_client.post(move_url, {"date": "2027-01-02", "schedule_version": 0}).status_code, 302)
        self.assertEqual(planned_operations(DAY, date(2026, 12, 31)), [])
        self.assertEqual([item.date for item in planned_operations(date(2027, 1, 1), date(2027, 1, 31))],
                         [date(2027, 1, 2), date(2027, 1, 10)])
        PaymentMethod.objects.filter(pk=self.cash.pk).update(active=False)
        confirm_url = reverse("ledger:plan-confirm", args=[rule.pk, "2026-12-10"])
        self.assertEqual(self.client.post(confirm_url, self.fields(schedule_version=0)).status_code, 409)
        self.assertEqual(self.client.post(confirm_url, self.fields(schedule_version=1)).status_code, 302)
        outcome = PlanOutcome.objects.get(plan=rule.plan)
        self.assertEqual(outcome.scheduled_date, date(2027, 1, 2))
        self.assertEqual(outcome.operation.payment_method_id, self.cash.pk)

    def test_queue_and_ended_rules(self):
        self.rule(title="Уже просрочено", month_days=[5])
        self.rule(title="Нужно сегодня", month_days=[7])
        self.rule(title="На неделе", month_days=[10])
        ended = self.rule(title="Истёкшее правило", start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
        with patch("ledger.plan_views.timezone.localdate", return_value=DAY):
            result = self.client.get(reverse("ledger:plan-list"))
        groups = dict(result.context["groups"])
        self.assertTrue(any(item.rule.title == "Уже просрочено" for item in groups["Просрочено"]))
        self.assertEqual([item.rule.title for item in groups["Сегодня"]], ["Нужно сегодня"])
        self.assertEqual([item.rule.title for item in groups["Ближайшие 7 дней"]], ["На неделе"])
        self.assertIn(ended, result.context["ended_rules"])
        self.assertNotIn(ended, result.context["rules"])

    def test_reports_keep_confirmed_planned_amount_and_link_to_filtered_journal(self):
        rule = self.rule(month_days=[10, 25])
        url = reverse("ledger:plan-confirm", args=[rule.pk, "2026-12-10"])
        self.assertEqual(self.client.post(url, self.fields(amount="850")).status_code, 302)
        self.purchase(kind=Operation.Kind.REFUND, amount="100")
        report = self.client.get(reverse("ledger:report"), {"first": "2026-12-01", "last": "2026-12-31"})
        self.assertIn(("Расходы", Decimal("1800"), Decimal("750"), Decimal("-1050")), report.context["comparisons"])
        drilldown = self.client.get(report.context["expenses"][0]["url"])
        self.assertEqual(len(drilldown.context["operations"]), 2)
        create = reverse("ledger:limit-create") + "?month=2026-12"
        self.assertEqual(self.editor_client.post(create, {"category": self.food.parent_id, "amount": "700"}).status_code, 302)
        limits = self.client.get(reverse("ledger:limits"), {"month": "2026-12"})
        row = next(item for item in limits.context["rows"] if item["category"].pk == self.food.parent_id)
        self.assertEqual(row["remaining"], Decimal("-50"))
        self.assertEqual(row["plan"], Decimal("1800"))
        limit = CategoryLimit.objects.get()
        self.assertEqual(self.client.post(reverse("ledger:limit-edit", args=[limit.pk]), {"amount": "800", "version": 1}).status_code, 302)
        self.assertEqual(self.editor_client.post(reverse("ledger:limit-edit", args=[limit.pk]), {"amount": "900", "version": 1}).status_code, 409)


class StartupCheckTests(SimpleTestCase):
    def test_check_commands_use_a_separate_database_without_migrations(self):
        with patch.object(start_local, "manage") as manage:
            start_local.check_application({"POSTGRES_DB": "family_finance"})
        self.assertEqual([call.args[0] for call in manage.call_args_list], ["check", "makemigrations", "collectstatic", "test"])
        for call in manage.call_args_list:
            self.assertEqual(call.kwargs["env"]["POSTGRES_DB"], "postgres")
            self.assertTrue(call.kwargs["env"]["POSTGRES_TEST_DB"].startswith("test_family_finance_"))


class ReleaseMigrationTests(TransactionTestCase):
    def test_existing_members_keep_admin_access_and_confirmed_plans_keep_their_amount(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("ledger", "0005_income_types"), *[node for node in latest if node[0] == "auth"]]
        try:
            executor.migrate(previous)
            old = executor.loader.project_state(previous).apps
            user = old.get_model("auth", "User").objects.create(username="existing-release-01-member")
            group, _ = old.get_model("auth", "Group").objects.get_or_create(name=FAMILY_GROUP)
            group.user_set.add(user)
            category, _ = old.get_model("ledger", "Category").objects.get_or_create(name="Старая категория")
            cash, _ = old.get_model("ledger", "PaymentMethod").objects.get_or_create(name="Старое средство", defaults={"kind": "cash"})
            operation = old.get_model("ledger", "Operation").objects.create(
                date=DAY, category=category, payment_method=cash, amount="850",
            )
            plan = old.get_model("ledger", "Plan").objects.create()
            rule = old.get_model("ledger", "PlanRule")
            rule.objects.create(
                plan=plan, title="Старый план", kind="expense", amount="900", category=category,
                payment_method=cash, frequency="monthly", start_date=date(2026, 12, 1), month_days=[10],
                previous_workday=True,
            )
            unshifted = rule.objects.create(
                plan=old.get_model("ledger", "Plan").objects.create(),
                title="Без переноса", kind="expense", amount="100", category=category,
                payment_method=cash, frequency="once", start_date=date(2026, 12, 12),
            )
            outcome = old.get_model("ledger", "PlanOutcome").objects.create(plan=plan, slot="2026-12-10", operation=operation)
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertEqual(FamilyMember.objects.get(user_id=user.pk).role, FamilyMember.Role.ADMIN)
        current = PlanOutcome.objects.get(pk=outcome.pk)
        self.assertEqual(current.operation_id, operation.pk)
        self.assertEqual(current.operation.amount, Decimal("850"))
        self.assertEqual(current.rule.amount, Decimal("900"))
        self.assertEqual(current.rule.workday_shift, PlanRule.WorkdayShift.PREVIOUS)
        self.assertEqual(PlanRule.objects.get(pk=unshifted.pk).workday_shift, PlanRule.WorkdayShift.NONE)
        self.assertTrue(current.confirmed)
        self.assertEqual(current.scheduled_date, date(2026, 12, 10))
