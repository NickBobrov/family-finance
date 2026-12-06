import uuid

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
    previous_workday = models.BooleanField(default=False)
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

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["plan", "slot"], name="one_outcome_per_plan_slot"),
        ]
