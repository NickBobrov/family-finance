import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from .business_calendar import is_workday, next_workday, previous_workday
from .members import FAMILY_GROUP
from .models import (
    Category, FamilyMember, IncomeType, Operation, PaymentBalance, PaymentMethod, Plan, PlanOutcome, PlanRule,
)
from .planning import planned_operations


class BudgetMvpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        group = Group.objects.create(name=FAMILY_GROUP)
        users = get_user_model().objects
        cls.member = users.create_user(username="family-member")
        cls.other = users.create_user(username="other-member")
        group.user_set.add(cls.member, cls.other)
        FamilyMember.objects.bulk_create([FamilyMember(user=member, role=FamilyMember.Role.ADMIN) for member in (cls.member, cls.other)])
        cls.food = Category.objects.get(parent__name="Продукты", name="Пятёрочка")
        cls.cash = PaymentMethod.objects.get(name="Наличные RUB")
        cls.salary = IncomeType.objects.get(name="Зарплата")

    def setUp(self):
        self.client.force_login(self.member)

    def rule(self, **overrides):
        data = {
            "plan": Plan.objects.create(),
            "title": "Интернет",
            "kind": Operation.Kind.EXPENSE,
            "amount": Decimal("2000.00"),
            "category": self.food,
            "payment_method": self.cash,
            "frequency": PlanRule.Frequency.ONCE,
            "start_date": date(2026, 12, 12),
        }
        data.update(overrides)
        return PlanRule.objects.create(**data)

    def confirm_fields(self, **changes):
        fields = {
            "date": "2026-12-13",
            "amount": "2000",
            "category": self.food.pk,
            "payment_method": self.cash.pk,
            "submission_id": uuid.uuid4(),
        }
        fields.update(changes)
        return fields

    def test_income_refund_and_report_use_actual_dates_and_categories(self):
        income = self.client.post(reverse("ledger:income-create"), {
            "date": "2026-12-04", "amount": "12000", "income_type": self.salary.pk,
            "submission_id": uuid.uuid4(),
        })
        self.assertRedirects(income, "/?date=2026-12-04")
        Operation.objects.create(date=date(2026, 12, 4), amount="5000", category=self.food, payment_method=self.cash)
        self.rule()
        with patch("ledger.journal_views.timezone.localdate", return_value=date(2026, 12, 4)):
            refund = self.client.post(reverse("ledger:refund-create"), self.confirm_fields(
                date="2026-11-19", amount="300"
            ))
        self.assertRedirects(refund, "/?date=2026-12-04")
        self.assertEqual(Operation.objects.get(kind="refund").date, date(2026, 12, 4))

        report = self.client.get(reverse("ledger:report"), {"first": "2026-12-01", "last": "2026-12-31"})
        totals = report.context["totals"]
        self.assertEqual(totals["income"], Decimal("12000"))
        self.assertEqual(totals["expenses"], Decimal("4700"))
        self.assertEqual(totals["difference"], Decimal("7300"))
        self.assertEqual(totals["expense_rows"], [{"label": "Продукты", "amount": Decimal("4700")}])
        self.assertContains(report, "vendor/chart.umd.min.js")

        empty = self.client.get(reverse("ledger:report"), {"first": "2026-12-12", "last": "2026-12-12"})
        self.assertFalse(empty.context["totals"]["has_operations"])
        self.assertContains(empty, "фактических операций нет")

    def test_one_form_creates_all_supported_frequencies(self):
        examples = (
            ("Разовая", "once", {"start_date": "2026-03-12"}),
            ("Недельная", "weekly", {"weekday": "1"}),
            ("Месячная", "monthly", {"month_days": "10, 25"}),
            ("Годовая", "yearly", {"start_date": "2025-03-15"}),
        )
        for title, frequency, extra in examples:
            data = {
                "title": title, "kind": "expense", "amount": "500", "category": self.food.pk,
                "start_date": "2026-03-01", "frequency": frequency, "submission_id": uuid.uuid4(),
            }
            data.update(extra)
            self.assertRedirects(self.client.post(reverse("ledger:plan-create"), data), reverse("ledger:plan-list"))
        occurrences = planned_operations(date(2026, 3, 10), date(2026, 3, 16))
        self.assertEqual([(item.date.day, item.rule.title) for item in occurrences], [
            (10, "Месячная"), (10, "Недельная"), (12, "Разовая"), (15, "Годовая"),
        ])

    def test_missing_month_day_and_working_saturday(self):
        rule = self.rule(
            frequency="monthly", start_date=date(2024, 5, 1), month_days=[30, 31],
            workday_shift=PlanRule.WorkdayShift.PREVIOUS,
        )
        items = planned_operations(date(2024, 6, 28), date(2024, 6, 28))
        self.assertEqual([item.slot for item in items], ["2024-06-30", "2024-06-31"])
        self.assertTrue(all(item.calendar_verified for item in items))
        self.assertTrue(is_workday(date(2027, 2, 20)))
        self.assertEqual(previous_workday(date(2027, 2, 22)), (date(2027, 2, 20), True))
        self.assertEqual(previous_workday(date(2026, 1, 9)), (date(2025, 12, 30), True))
        self.assertEqual(next_workday(date(2027, 2, 20)), (date(2027, 2, 20), True))
        rule.workday_shift = PlanRule.WorkdayShift.NEXT
        rule.save(update_fields=["workday_shift"])
        items = planned_operations(date(2024, 6, 28), date(2024, 7, 1))
        self.assertEqual([(item.slot, item.date) for item in items], [
            ("2024-06-31", date(2024, 6, 28)), ("2024-06-30", date(2024, 7, 1)),
        ])

    def test_salary_rule_uses_the_production_calendar(self):
        fields = {
            "title": "Моя зарплата", "kind": "income", "income_type": self.salary.pk,
            "amount": "5500", "frequency": "monthly", "month_days": "10, 25",
            "start_date": "2026-10-01",
        }
        self.assertRedirects(self.client.post(
            reverse("ledger:plan-create"), {**fields, "submission_id": uuid.uuid4()},
        ), reverse("ledger:plan-list"))
        period = date(2026, 10, 1), date(2026, 10, 31)
        items = planned_operations(*period)
        self.assertEqual([item.date.day for item in items], [9, 23])

        with patch("ledger.plan_views.timezone.localdate", return_value=period[0]):
            self.assertRedirects(self.client.post(
                reverse("ledger:plan-edit", args=[items[0].rule.pk]),
                {**fields, "workday_shift": PlanRule.WorkdayShift.NEXT},
            ), reverse("ledger:plan-list"))
        self.assertEqual([item.date.day for item in planned_operations(*period)], [12, 26])

    def test_next_workday_crosses_the_year_and_end_of_the_rule(self):
        create = reverse("ledger:plan-create")
        self.assertContains(self.client.get(create), "На следующий рабочий день")
        self.assertRedirects(self.client.post(create, {
            "title": "Интернет", "kind": "expense", "amount": "500", "category": self.food.pk,
            "payment_method": self.cash.pk, "frequency": "monthly", "month_days": "31",
            "start_date": "2026-12-01", "end_date": "2026-12-31",
            "workday_shift": PlanRule.WorkdayShift.NEXT, "submission_id": uuid.uuid4(),
        }), reverse("ledger:plan-list"))
        nominal = date(2026, 12, 31)
        due = date(2027, 1, 11)
        self.assertEqual(planned_operations(nominal, nominal), [])
        journal = self.client.get(reverse("ledger:expense-list"), {"date": due.isoformat()})
        calendar = self.client.get(reverse("ledger:calendar"), {"month": "2027-01"})
        for items in (journal.context["plans"], calendar.context["items"]):
            self.assertEqual([(item.slot, item.date, item.calendar_verified) for item in items], [
                (nominal.isoformat(), due, True),
            ])
        report = self.client.get(reverse("ledger:report"), {"first": "2027-01-01", "last": "2027-01-31"})
        self.assertEqual(report.context["comparisons"][1][1], Decimal("500"))
        confirm = reverse("ledger:plan-confirm", args=[PlanRule.objects.get().pk, nominal.isoformat()])
        self.assertEqual(self.client.get(confirm).context["form"].initial["date"], due)

    def test_confirm_retry_skip_conflict_and_deleted_actual(self):
        rule = self.rule()
        arguments = [rule.pk, "2026-12-12"]
        confirm_url = reverse("ledger:plan-confirm", args=arguments)
        skip_url = reverse("ledger:plan-skip", args=arguments)
        fields = self.confirm_fields(amount="1800,50")
        self.assertRedirects(self.client.post(confirm_url, fields), "/?date=2026-12-13")
        self.assertRedirects(self.client.post(confirm_url, fields), "/?date=2026-12-13")
        another = Client()
        another.force_login(self.other)
        self.assertEqual(another.post(skip_url).status_code, 409)
        self.assertEqual(PlanOutcome.objects.count(), 1)
        record = Operation.objects.get()
        self.assertEqual(record.amount, Decimal("1800.50"))
        self.assertEqual(record.date, date(2026, 12, 13))
        self.assertRedirects(self.client.post(
            reverse("ledger:expense-delete", args=[record.pk]), {"version": record.version}
        ), "/?date=2026-12-13")
        self.assertEqual(planned_operations(date(2026, 12, 12), date(2026, 12, 12)), [])
        self.assertFalse(Operation.objects.exists())

    def test_skip_one_occurrence_preserves_the_next_one(self):
        rule = self.rule(frequency="weekly", weekday=5)
        self.assertRedirects(self.client.post(
            reverse("ledger:plan-skip", args=[rule.pk, "2026-12-12"])
        ), "/?date=2026-12-12")
        remaining = planned_operations(date(2026, 12, 12), date(2026, 12, 20))
        self.assertEqual([item.date for item in remaining], [date(2026, 12, 19)])

    def test_editing_and_stopping_only_affect_future_unconfirmed_slots(self):
        rule = self.rule(frequency="monthly", start_date=date(2026, 12, 1), month_days=[10, 25])
        self.assertRedirects(self.client.post(
            reverse("ledger:plan-confirm", args=[rule.pk, "2026-12-25"]),
            self.confirm_fields(date="2026-12-25"),
        ), "/?date=2026-12-25")
        with patch("ledger.plan_views.timezone.localdate", return_value=date(2026, 12, 15)):
            self.assertRedirects(self.client.post(reverse("ledger:plan-edit", args=[rule.pk]), {
                "title": rule.title, "kind": rule.kind, "amount": "3000",
                "category": self.food.pk, "payment_method": self.cash.pk,
                "frequency": "monthly", "month_days": "10,25", "start_date": "2026-12-01",
            }), reverse("ledger:plan-list"))
        changes = planned_operations(date(2026, 12, 1), date(2027, 1, 31))
        self.assertEqual([(item.date, item.rule.amount) for item in changes], [
            (date(2026, 12, 10), Decimal("2000")),
            (date(2027, 1, 10), Decimal("3000")),
            (date(2027, 1, 25), Decimal("3000")),
        ])
        current_rule = rule.plan.rules.get(effective_through__isnull=True)
        with patch("ledger.plan_views.timezone.localdate", return_value=date(2026, 12, 16)):
            self.assertRedirects(self.client.post(
                reverse("ledger:plan-stop", args=[current_rule.pk])
            ), reverse("ledger:plan-list"))
        remaining = planned_operations(date(2026, 12, 1), date(2027, 1, 31))
        self.assertEqual([item.date for item in remaining], [date(2026, 12, 10)])
        self.assertEqual(Operation.objects.get().date, date(2026, 12, 25))

    def test_editing_hidden_payment_method_preserves_expense_and_excludes_new_choice(self):
        record = Operation.objects.create(date=date(2026, 12, 4), amount="100", category=self.food, payment_method=self.cash)
        PaymentMethod.objects.filter(pk=self.cash.pk).update(active=False)
        self.assertRedirects(self.client.post(
            reverse("ledger:catalog-edit", args=["payments", self.cash.pk]),
            {"name": "Наличные семьи", "kind": "cash"},
        ), f"{reverse('ledger:catalog-list', args=['payments'])}#catalog-item-{self.cash.pk}")
        create = self.client.get(reverse("ledger:expense-create"))
        self.assertFalse(create.context["form"].fields["payment_method"].queryset.filter(pk=self.cash.pk).exists())
        edit = self.client.get(reverse("ledger:expense-edit", args=[record.pk]))
        self.assertTrue(edit.context["form"].fields["payment_method"].queryset.filter(pk=self.cash.pk).exists())

    def test_add_subcategory_has_preselected_parent_and_opens_its_branch(self):
        root = self.food.parent
        url = reverse("ledger:catalog-add-child", args=[root.pk])
        catalog_url = reverse("ledger:catalog-list", args=["categories"])
        catalog = self.client.get(catalog_url)
        self.assertContains(catalog, f'aria-label="Подкатегории «{root.name}»"')
        self.assertContains(catalog, url)
        form = self.client.get(url).context["form"]
        self.assertEqual(form["parent"].value(), root.pk)
        self.assertTrue(form.fields["parent"].required)

        result = self.client.post(url, {"name": "Молочные продукты", "parent": root.pk})
        branch_url = f"{catalog_url}?category={root.pk}#category-{root.pk}"
        self.assertRedirects(result, branch_url)
        self.assertTrue(Category.objects.filter(name="Молочные продукты", parent=root).exists())
        self.assertContains(self.client.get(branch_url), f'aria-controls="category-children-{root.pk}" aria-expanded="true"')
        self.assertEqual(self.client.get(reverse("ledger:catalog-add-child", args=[self.food.pk])).status_code, 404)

    def test_moving_a_subcategory_keeps_its_expense_in_the_new_report_group(self):
        new_root = Category.objects.get(name="Дом и быт", parent__isnull=True)
        record = Operation.objects.create(
            date=date(2026, 12, 4), amount="250.50", category=self.food, payment_method=self.cash
        )
        response = self.client.post(reverse("ledger:catalog-edit", args=["categories", self.food.pk]), {
            "name": "Покупки для дома", "parent": new_root.pk,
        })
        self.assertRedirects(
            response, f"{reverse('ledger:catalog-list', args=['categories'])}?category={new_root.pk}#category-{new_root.pk}"
        )
        record.refresh_from_db()
        self.assertEqual(record.category_id, self.food.pk)
        journal = self.client.get(reverse("ledger:expense-list"), {"date": "2026-12-04"})
        self.assertContains(journal, "Дом и быт → Покупки для дома")
        report = self.client.get(reverse("ledger:report"), {"first": "2026-12-01", "last": "2026-12-31"})
        self.assertEqual(
            report.context["totals"]["expense_rows"],
            [{"label": "Дом и быт", "amount": Decimal("250.50")}],
        )

    def test_category_edit_rejects_a_third_level_and_duplicate_names(self):
        root = self.food.parent
        edit = reverse("ledger:catalog-edit", args=["categories", self.food.pk])
        response = self.client.post(edit, {"name": "Новая", "parent": self.food.pk})
        self.assertIn("parent", response.context["form"].errors)
        sibling = Category.objects.create(name="Овощи", parent=root)
        response = self.client.post(edit, {"name": sibling.name, "parent": root.pk})
        self.assertIn("name", response.context["form"].errors)
        self.food.refresh_from_db()
        self.assertEqual(self.food.parent, root)
        self.assertEqual(self.food.name, "Пятёрочка")

    def test_renaming_a_hidden_root_preserves_its_children_in_history(self):
        root = self.food.parent
        root.active = False
        root.save(update_fields=["active"])
        another_root = Category.objects.get(name="Транспорт", parent__isnull=True)
        record = Operation.objects.create(amount="100", category=self.food, payment_method=self.cash)
        result = self.client.post(reverse("ledger:catalog-edit", args=["categories", root.pk]), {
            "name": "Покупки", "parent": another_root.pk,
        })
        self.assertRedirects(
            result, f"{reverse('ledger:catalog-list', args=['categories'])}?category={root.pk}#category-{root.pk}"
        )
        root.refresh_from_db()
        self.assertIsNone(root.parent_id)
        self.assertFalse(root.active)
        create = self.client.get(reverse("ledger:expense-create"))
        self.assertFalse(create.context["form"].fields["category"].queryset.filter(pk=self.food.pk).exists())
        edit = self.client.get(reverse("ledger:expense-edit", args=[record.pk]))
        self.assertTrue(edit.context["form"].fields["category"].queryset.filter(pk=self.food.pk).exists())
        self.assertContains(edit, "Покупки → Пятёрочка")

    def test_catalog_menu_opens_individual_lists(self):
        menu = self.client.get(reverse("ledger:catalogs"))
        catalogs = {
            "categories": ("Категории расходов", self.food),
            "payments": ("Платёжные средства", self.cash),
            "incomes": ("Виды доходов", self.salary),
        }
        for key, (title, record) in catalogs.items():
            with self.subTest(catalog=key):
                url = reverse("ledger:catalog-list", args=[key])
                edit_url = reverse("ledger:catalog-edit", args=[key, record.pk])
                self.assertContains(menu, f'href="{url}"')
                self.assertNotContains(menu, edit_url)
                listing = self.client.get(url)
                self.assertContains(listing, f"<h1>{title}</h1>", html=True)
                self.assertContains(listing, edit_url)
                self.assertNotContains(listing, 'name="active"')
                self.assertNotContains(self.client.get(edit_url), 'name="active"')
                for other_key, (_, other_record) in catalogs.items():
                    if other_key != key:
                        self.assertNotContains(listing, reverse("ledger:catalog-edit", args=[other_key, other_record.pk]))

    def test_removing_unused_catalog_entries_requires_confirmation(self):
        root = Category.objects.create(name="Тестовая категория")
        child = Category.objects.create(name="Тестовая подкатегория", parent=root)
        payment = PaymentMethod.objects.create(name="Тестовая карта", kind=PaymentMethod.Kind.CREDIT)
        income = IncomeType.objects.create(name="Тестовый доход")
        records = (
            ("categories", child, f"?category={root.pk}#category-{root.pk}"),
            ("categories", root, ""),
            ("payments", payment, ""),
            ("incomes", income, ""),
        )
        for catalog, record, anchor in records:
            with self.subTest(catalog=catalog, name=record.name):
                listing = reverse("ledger:catalog-list", args=[catalog])
                remove = reverse("ledger:catalog-delete", args=[catalog, record.pk])
                self.assertContains(self.client.get(listing), f'action="{remove}"')
                opened = self.client.get(remove, follow=True)
                self.assertEqual(opened.request["PATH_INFO"], listing)
                self.assertEqual(opened.context["delete_target"], record.pk)
                self.assertContains(opened, "Подтвердить удаление")
                self.assertTrue(type(record).objects.filter(pk=record.pk).exists())
                revision = {"revision": record.revision}
                self.assertRedirects(self.client.post(remove, revision), listing + anchor)
                self.assertFalse(type(record).objects.filter(pk=record.pk).exists())
                self.assertRedirects(self.client.post(remove, revision), listing)

    def test_catalog_deletion_preserves_categories_plans_and_balances_in_use(self):
        category_url = reverse("ledger:catalog-delete", args=["categories", self.food.pk])
        self.assertEqual(self.client.get(category_url, follow=True).context["delete_dependencies"], [])
        expense = Operation.objects.create(amount="250.50", category=self.food, payment_method=self.cash)
        self.rule(kind=Operation.Kind.INCOME, category=None, income_type=self.salary)
        PaymentBalance.objects.create(
            payment_method=self.cash, starts_on=date(2026, 12, 8), opening_amount="2000.00",
        )

        for catalog, record, context in (
            ("categories", self.food, "Операции в журнале"),
            ("categories", self.food.parent, "Подкатегории"),
            ("incomes", self.salary, "Плановые правила"),
            ("payments", self.cash, "Остатки"),
        ):
            with self.subTest(catalog=catalog, context=context):
                remove = reverse("ledger:catalog-delete", args=[catalog, record.pk])
                blocked = self.client.post(remove, {"revision": record.revision}, HTTP_ACCEPT="application/json")
                self.assertEqual(blocked.status_code, 409)
                self.assertIn(context, blocked.json()["dependencies"])
                preview = self.client.get(remove, HTTP_ACCEPT="application/json")
                self.assertIn(context, preview.json()["dependencies"])
                self.assertTrue(type(record).objects.filter(pk=record.pk).exists())
        payment_url = reverse("ledger:catalog-delete", args=["payments", self.cash.pk])
        blocked = self.client.post(payment_url, {"revision": self.cash.revision}, follow=True)
        self.assertEqual(blocked.request["PATH_INFO"], reverse("ledger:catalog-list", args=["payments"]))
        self.assertIn("Остатки", blocked.context["delete_dependencies"])
        expense.refresh_from_db()
        self.assertEqual(expense.category_id, self.food.pk)
        self.assertEqual(expense.payment_method_id, self.cash.pk)

    def test_catalog_deletion_rechecks_revision_and_permissions(self):
        record = IncomeType.objects.create(name="Дополнительный доход")
        remove = reverse("ledger:catalog-delete", args=["incomes", record.pk])
        opened = self.client.get(remove, follow=True)
        self.assertContains(opened, record.name)
        revision = record.revision
        IncomeType.objects.filter(pk=record.pk).update(name="Доход от продажи вещей")
        stale = self.client.post(remove, {"revision": revision}, follow=True)
        self.assertEqual(stale.context["delete_target"], record.pk)
        self.assertContains(stale, "Доход от продажи вещей")
        self.assertContains(stale, "Другой участник изменил запись")

        FamilyMember.objects.filter(user=self.other).update(role=FamilyMember.Role.VIEWER)
        self.client.force_login(self.other)
        record.refresh_from_db()
        self.assertEqual(self.client.post(remove, {"revision": record.revision}).status_code, 403)
        listing = self.client.get(reverse("ledger:catalog-list", args=["incomes"]))
        self.assertNotContains(listing, remove)
        self.assertTrue(IncomeType.objects.filter(pk=record.pk).exists())

    def test_inline_catalog_deletion_refreshes_stale_confirmation_and_accepts_retries(self):
        record = IncomeType.objects.create(name="Временный доход")
        remove = reverse("ledger:catalog-delete", args=["incomes", record.pk])
        request = {"HTTP_ACCEPT": "application/json"}
        response = self.client.get(remove, **request)
        preview = response.json()
        self.assertEqual(preview["name"], record.name)
        self.assertEqual(preview["dependencies"], [])
        self.assertTrue(IncomeType.objects.filter(pk=record.pk).exists())

        IncomeType.objects.filter(pk=record.pk).update(name="Доход после правки")
        conflict = self.client.post(remove, {"revision": preview["revision"]}, **request)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["name"], "Доход после правки")
        self.assertTrue(IncomeType.objects.filter(pk=record.pk).exists())
        data = {"revision": conflict.json()["revision"]}
        for expected in ("Запись удалена.", "Запись уже удалена."):
            result = self.client.post(remove, data, **request)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {"deleted": True, "message": expected})
        self.assertFalse(IncomeType.objects.filter(pk=record.pk).exists())

    def test_catalog_search_finds_subcategory_with_its_parent_and_preserves_return(self):
        catalog_url = reverse("ledger:catalog-list", args=["categories"])
        query = "ПРОДУКТЫ пятер"
        search = self.client.get(catalog_url, {"q": query})
        self.assertContains(search, self.food.name)
        self.assertNotContains(search, "Перекрёсток")
        self.assertContains(search, f'aria-controls="category-children-{self.food.parent_id}" aria-expanded="true"')
        edit_url = reverse("ledger:catalog-edit", args=["categories", self.food.pk])
        editor = self.client.get(edit_url, {"q": query})
        back_url = editor.context["back_url"]
        self.assertTrue(back_url.startswith(catalog_url))
        self.assertContains(self.client.get(back_url), self.food.name)
        self.assertContains(self.client.get(catalog_url, {"q": "Нет такой записи"}), "ничего не найдено")

    def test_category_tree_creates_each_level_and_rejects_duplicate_or_third_level(self):
        url = reverse("ledger:category-tree-create")
        create_root = self.client.post(url, {"name": "Техника"})
        self.assertEqual(create_root.status_code, 201)
        root = Category.objects.get(name="Техника", parent=None)
        self.assertTrue(root.active)
        self.assertIn(f'data-tree-children="{root.pk}"', create_root.json()["row_html"])

        fields = {"name": "Аксессуары", "parent": root.pk}
        create_child = self.client.post(url, fields)
        self.assertEqual(create_child.status_code, 201)
        child = Category.objects.get(name="Аксессуары", parent=root)
        self.assertTrue(child.active)
        self.assertEqual(create_child.json()["category"]["id"], child.pk)
        self.assertEqual(self.client.post(url, fields).status_code, 400)
        self.assertEqual(Category.objects.filter(name=child.name, parent=root).count(), 1)
        self.assertEqual(self.client.post(url, {**fields, "parent": child.pk}).json()["field"], "parent")

    def test_category_tree_rejects_a_stale_edit_and_accepts_a_retry_of_the_same_change(self):
        url = reverse("ledger:category-tree-edit", args=[self.food.pk])
        fields = {
            "name": "Супермаркет", "parent": self.food.parent_id, "tree_parent": self.food.parent_id,
            "revision": self.food.revision,
        }
        first = self.client.post(url, fields)
        self.assertEqual(first.status_code, 200)
        other_client = Client()
        other_client.force_login(self.other)
        conflict = other_client.post(url, {**fields, "name": "Магазин"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["category"]["name"], "Супермаркет")
        self.assertEqual(self.client.post(url, fields).status_code, 200)
        self.food.refresh_from_db()
        self.assertEqual(self.food.name, "Супермаркет")

    def test_category_tree_moves_hidden_subcategory_without_changing_expense_reference(self):
        record = Operation.objects.create(amount="250.50", category=self.food, payment_method=self.cash)
        self.food.active = False
        self.food.save(update_fields=["active"])
        root = Category.objects.get(name="Дом и быт", parent=None)
        url = reverse("ledger:category-tree-edit", args=[self.food.pk])
        result = self.client.post(url, {
            "name": "Семейные покупки", "parent": root.pk, "tree_parent": self.food.parent_id,
            "revision": self.food.revision,
        })
        self.assertEqual(result.status_code, 200)
        self.assertIn(f'data-tree-children="{root.pk}"', result.json()["branch_html"])
        self.food.refresh_from_db()
        record.refresh_from_db()
        self.assertEqual(record.category_id, self.food.pk)
        self.assertEqual(str(record.category), "Дом и быт → Семейные покупки")
        self.assertFalse(self.food.active)

    def test_payment_creation_returns_to_the_created_record(self):
        response = self.client.post(reverse("ledger:catalog-create", args=["payments"]), {
            "name": "Тестовая карта", "kind": "debit",
        })
        payment = PaymentMethod.objects.get(name="Тестовая карта")
        catalog_url = reverse("ledger:catalog-list", args=["payments"])
        self.assertRedirects(response, f"{catalog_url}#catalog-item-{payment.pk}")
        search = self.client.get(catalog_url, {"q": "КАРТА"})
        self.assertContains(search, payment.name)
        self.assertNotContains(search, self.cash.name)

    def test_inline_payment_creation_requires_a_kind_and_keeps_a_blank_row_available(self):
        url = reverse("ledger:catalog-inline-create", args=["payments"])
        fields = {"name": "Тестовая карта"}
        missing_kind = self.client.post(url, fields)
        self.assertEqual(missing_kind.status_code, 400)
        self.assertEqual(missing_kind.json()["field"], "kind")
        self.assertFalse(PaymentMethod.objects.filter(name=fields["name"]).exists())
        saved = self.client.post(url, {**fields, "kind": "debit"})
        self.assertEqual(saved.status_code, 201)
        payment = PaymentMethod.objects.get(name=fields["name"])
        self.assertTrue(payment.active)
        self.assertEqual(saved.json()["record"]["id"], payment.pk)
        self.assertIn(f'id="catalog-item-{payment.pk}"', saved.json()["row_html"])
        catalog = self.client.get(reverse("ledger:catalog-list", args=["payments"]))
        self.assertContains(catalog, 'placeholder="Новое платёжное средство"')

    def test_inline_flat_catalog_edits_preserve_links_and_reject_stale_changes(self):
        record = Operation.objects.create(amount="250.50", category=self.food, payment_method=self.cash)
        payment_url = reverse("ledger:catalog-inline-edit", args=["payments", self.cash.pk])
        payment_fields = {"name": "Карта семьи", "kind": "debit", "revision": self.cash.revision}
        result = self.client.post(payment_url, payment_fields)
        self.assertEqual(result.status_code, 200)
        record.refresh_from_db()
        self.assertEqual(record.payment_method_id, self.cash.pk)
        self.assertEqual(record.payment_method.kind, PaymentMethod.Kind.DEBIT)
        self.assertTrue(record.payment_method.active)

        income_url = reverse("ledger:catalog-inline-edit", args=["incomes", self.salary.pk])
        old_revision = self.salary.revision
        result = self.client.post(income_url, {"name": "Зарплата семьи", "revision": old_revision})
        self.assertEqual(result.status_code, 200)
        other_client = Client()
        other_client.force_login(self.other)
        stale = other_client.post(income_url, {"name": "Выплата за месяц", "revision": old_revision})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["record"]["name"], "Зарплата семьи")
        self.salary.refresh_from_db()
        self.assertTrue(self.salary.previous_workday)
        self.assertTrue(self.salary.active)

    def test_calendar_and_new_routes_require_family_membership(self):
        self.rule()
        calendar = self.client.get(reverse("ledger:calendar"), {"month": "2026-12"})
        self.assertContains(calendar, "Интернет")
        self.assertContains(calendar, "План 1")
        guest = Client()
        for view in ("calendar", "plan-list", "plan-create", "report", "income-create", "refund-create"):
            self.assertEqual(guest.get(reverse("ledger:" + view)).status_code, 302)
        self.assertEqual(guest.get(reverse("ledger:catalog-list", args=["categories"])).status_code, 302)


class BudgetUpgradeTests(TransactionTestCase):
    def test_previous_expense_survives_upgrade(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("ledger", "0002_default_catalogs")]
        try:
            executor.migrate(previous)
            old = executor.loader.project_state(previous).apps
            category, _ = old.get_model("ledger", "Category").objects.get_or_create(name="Старая категория")
            payment, _ = old.get_model("ledger", "PaymentMethod").objects.get_or_create(
                name="Старая карта", defaults={"kind": "debit"}
            )
            expense = old.get_model("ledger", "Expense").objects.create(
                date=date(2026, 11, 4), amount="1099.90", category_id=category.pk,
                payment_method_id=payment.pk, comment="Старая запись", version=3,
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
        upgraded = Operation.objects.get(pk=expense.pk)
        self.assertEqual(upgraded.kind, "expense")
        self.assertEqual(upgraded.amount, Decimal("1099.90"))
        self.assertEqual(upgraded.version, 3)
        self.assertEqual(upgraded.submission_id, expense.submission_id)
        self.assertEqual(upgraded.category_id, category.pk)
        self.assertEqual(upgraded.payment_method_id, payment.pk)
        self.assertEqual(upgraded.comment, "Старая запись")
