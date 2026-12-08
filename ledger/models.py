import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.crypto import salted_hmac


def catalog_revision(record, *values):
    fields = (record.pk, *values)
    key = f"ledger.{record._meta.model_name}.revision"
    return salted_hmac(key, repr(fields), algorithm="sha256").hexdigest()


class Category(models.Model):
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="children",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(parent__isnull=True),
                name="unique_root_category",
            ),
            models.UniqueConstraint(
                fields=["parent", "name"],
                name="unique_subcategory",
            ),
        ]

    @property
    def revision(self):
        return catalog_revision(self, self.name, self.parent_id, self.active)

    def __str__(self):
        if self.parent_id:
            return f"{self.parent.name} → {self.name}"
        return self.name


class PaymentMethod(models.Model):
    class Kind(models.TextChoices):
        CASH = "cash", "Наличные"
        DEBIT = "debit", "Дебетовая карта"
        CREDIT = "credit", "Кредитная карта"

    name = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    @property
    def revision(self):
        return catalog_revision(self, self.name, str(self.kind), self.active)

    def __str__(self):
        return self.name


class PaymentBalance(models.Model):
    payment_method = models.OneToOneField(PaymentMethod, on_delete=models.PROTECT, primary_key=True, related_name="balance")
    starts_on = models.DateField()
    opening_amount = models.DecimalField(max_digits=18, decimal_places=2)
    credit_limit = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    submission_id = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(credit_limit__isnull=True) | models.Q(credit_limit__gte=0),
                name="nonnegative_credit_limit",
            ),
        ]


class PaymentTransfer(models.Model):
    source = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, related_name="outgoing_transfers")
    destination = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, related_name="incoming_transfers")
    date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    comment = models.CharField(max_length=250, blank=True)
    version = models.PositiveIntegerField(default=1, editable=False)
    submission_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        ordering = ["-date", "-pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_transfer_amount"),
            models.CheckConstraint(
                condition=~models.Q(source=models.F("destination")),
                name="transfer_between_distinct_methods",
            ),
        ]


class IncomeType(models.Model):
    name = models.CharField(max_length=100, unique=True)
    active = models.BooleanField(default=True)
    previous_workday = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    @property
    def revision(self):
        return catalog_revision(self, self.name, self.active)

    def __str__(self):
        return self.name


class Operation(models.Model):
    class Kind(models.TextChoices):
        EXPENSE = "expense", "Расход"
        INCOME = "income", "Доход"
        REFUND = "refund", "Возврат"

    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.EXPENSE)
    date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, null=True, blank=True)
    income_type = models.ForeignKey(IncomeType, on_delete=models.PROTECT, null=True, blank=True)
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, null=True, blank=True)
    purchase = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="refunds")
    comment = models.CharField(max_length=250, blank=True)
    version = models.PositiveIntegerField(default=1, editable=False)
    submission_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        ordering = ["-date", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="expense_positive_amount",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="income", income_type__isnull=False, category__isnull=True)
                    | models.Q(
                        kind__in=["expense", "refund"],
                        category__isnull=False,
                        payment_method__isnull=False,
                        income_type__isnull=True,
                    )
                ),
                name="operation_required_classification",
            ),
            models.CheckConstraint(
                condition=models.Q(purchase__isnull=True) | models.Q(kind="refund"),
                name="purchase_link_only_for_refunds",
            ),
        ]

    @property
    def classification(self):
        return self.income_type if self.kind == self.Kind.INCOME else self.category


class Plan(models.Model):
    submission_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)


class PlanRule(models.Model):
    class Frequency(models.TextChoices):
        ONCE = "once", "Разовая"
        WEEKLY = "weekly", "Раз в неделю"
        MONTHLY = "monthly", "Раз в месяц"
        YEARLY = "yearly", "Раз в год"

    class WorkdayShift(models.TextChoices):
        NONE = "none", "Не переносить"
        PREVIOUS = "previous", "На предыдущий рабочий день"
        NEXT = "next", "На следующий рабочий день"

    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="rules")
    title = models.CharField(max_length=100)
    kind = models.CharField(max_length=8, choices=Operation.Kind.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, null=True, blank=True)
    income_type = models.ForeignKey(IncomeType, on_delete=models.PROTECT, null=True, blank=True)
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, null=True, blank=True)
    frequency = models.CharField(max_length=7, choices=Frequency.choices)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    month_days = models.JSONField(default=list, blank=True)
    workday_shift = models.CharField(max_length=8, choices=WorkdayShift.choices, default=WorkdayShift.NONE)
    effective_from = models.DateField(null=True, blank=True)
    effective_through = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["plan"],
                condition=models.Q(effective_through__isnull=True),
                name="one_current_rule_per_plan",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="plan_positive_amount",
            ),
        ]

    @property
    def classification(self):
        return self.income_type if self.kind == Operation.Kind.INCOME else self.category


class PlanOutcome(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    slot = models.CharField(max_length=10)
    operation = models.OneToOneField(Operation, on_delete=models.SET_NULL, null=True, blank=True)
    rule = models.ForeignKey(PlanRule, on_delete=models.PROTECT, null=True, blank=True)
    scheduled_date = models.DateField(null=True, blank=True, db_index=True)
    confirmed = models.BooleanField(default=False)
    original = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["plan", "slot"], name="one_outcome_per_plan_slot"),
        ]


class PlanAdjustment(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    slot = models.CharField(max_length=10)
    date = models.DateField(db_index=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plan", "slot"], name="one_adjustment_per_plan_slot")]


class FamilyMember(models.Model):
    class Role(models.TextChoices):
        ADMIN = "admin", "Администратор"
        EDITOR = "editor", "Редактор"
        VIEWER = "viewer", "Только просмотр"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="budget_membership")
    role = models.CharField(max_length=6, choices=Role.choices)


class BudgetDay(models.Model):
    date = models.DateField(primary_key=True)
    closed = models.BooleanField(default=False)


class AuditEvent(models.Model):
    class Action(models.TextChoices):
        OPERATION_CREATED = "operation_created", "Добавление операции"
        OPERATION_UPDATED = "operation_updated", "Изменение операции"
        OPERATION_DELETED = "operation_deleted", "Удаление операции"
        DAY_CLOSED = "day_closed", "Закрытие дня"
        DAY_OPENED = "day_opened", "Открытие дня"
        MEMBER_CREATED = "member_created", "Добавление участника"
        MEMBER_UPDATED = "member_updated", "Изменение доступа"
        PASSWORD_CHANGED = "password_changed", "Восстановление пароля"
        PLAN_ADJUSTED = "plan_adjusted", "Перенос планового срока"
        BALANCE_SET = "balance_set", "Сверка остатка"
        TRANSFER_CREATED = "transfer_created", "Добавление перевода"
        TRANSFER_UPDATED = "transfer_updated", "Изменение перевода"
        TRANSFER_DELETED = "transfer_deleted", "Удаление перевода"

    action = models.CharField(max_length=20, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    subject = models.CharField(max_length=250, blank=True)
    day = models.DateField(null=True, blank=True, db_index=True)
    operation_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class CategoryLimit(models.Model):
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    month = models.DateField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["category", "month"], name="one_limit_per_category_month"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_category_limit"),
        ]
