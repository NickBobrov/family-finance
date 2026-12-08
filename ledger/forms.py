from decimal import Decimal

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.db.models import Q

from .models import Category, IncomeType, Operation, PaymentMethod, PlanRule


def date_field(label="Дата", **kwargs):
    return forms.DateField(
        label=label,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        **kwargs,
    )


def amount_field():
    return forms.DecimalField(
        label="Сумма, ₽",
        min_value=Decimal("0.01"),
        max_digits=12,
        decimal_places=2,
        localize=True,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "0,00"}),
    )


def category_field(required=True):
    return forms.ModelChoiceField(
        label="Категория",
        queryset=Category.objects.none(),
        empty_label="Выберите категорию",
        widget=forms.Select(attrs={"data-category-picker": ""}),
        required=required,
    )


def income_type_field(required=True):
    return forms.ModelChoiceField(
        label="Вид дохода",
        queryset=IncomeType.objects.none(),
        required=required,
    )


def payment_method_field(required=True):
    return forms.ModelChoiceField(
        label="Платёжное средство",
        queryset=PaymentMethod.objects.none(),
        empty_label="Выберите средство",
        required=required,
    )


def set_catalog_choices(form, record=None):
    if "category" in form.fields:
        active_path = Q(active=True) & (Q(parent__isnull=True) | Q(parent__active=True))
        form.fields["category"].queryset = Category.objects.filter(
            active_path | Q(pk=getattr(record, "category_id", None))
        ).select_related("parent")
    if "income_type" in form.fields:
        form.fields["income_type"].queryset = IncomeType.objects.filter(
            Q(active=True) | Q(pk=getattr(record, "income_type_id", None))
        )
    form.fields["payment_method"].queryset = PaymentMethod.objects.filter(
        Q(active=True) | Q(pk=getattr(record, "payment_method_id", None))
    )


class DayForm(forms.Form):
    date = date_field()


class PeriodForm(forms.Form):
    first = date_field("Начало периода")
    last = date_field("Конец периода")

    def clean(self):
        data = super().clean()
        first, last = data.get("first"), data.get("last")
        if first and last and first > last:
            self.add_error("last", "Конец периода должен быть не раньше начала.")
        return data


class JournalForm(PeriodForm):
    kind = forms.ChoiceField(label="Вид операции", required=False, choices=[("", "Все операции"), *Operation.Kind.choices])
    category = forms.ModelChoiceField(label="Категория", required=False, queryset=Category.objects.none(), empty_label="Все категории")
    income_type = forms.ModelChoiceField(label="Вид дохода", required=False, queryset=IncomeType.objects.none(), empty_label="Все виды")
    payment_method = forms.ModelChoiceField(label="Платёжное средство", required=False, queryset=PaymentMethod.objects.none(), empty_label="Все средства")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = Category.objects.select_related("parent")
        self.fields["income_type"].queryset = IncomeType.objects.all()
        self.fields["payment_method"].queryset = PaymentMethod.objects.all()


class OperationForm(forms.Form):
    date = date_field()
    amount = amount_field()
    category = category_field()
    income_type = income_type_field()
    payment_method = payment_method_field()
    comment = forms.CharField(
        label="Комментарий", max_length=250, required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def __init__(self, *args, kind=Operation.Kind.EXPENSE, record=None, fixed_date=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        if kind == Operation.Kind.INCOME:
            self.fields.pop("category")
            self.fields["payment_method"].required = False
        else:
            self.fields.pop("income_type")
        set_catalog_choices(self, record)
        if fixed_date:
            self.initial["date"] = fixed_date
            self.fields["date"].disabled = True

    def operation_data(self):
        return {
            "kind": self.kind,
            "date": self.cleaned_data["date"],
            "amount": self.cleaned_data["amount"],
            "category": self.cleaned_data.get("category"),
            "income_type": self.cleaned_data.get("income_type"),
            "payment_method": self.cleaned_data["payment_method"],
            "comment": self.cleaned_data["comment"],
        }


class OperationCreateForm(OperationForm):
    submission_id = forms.UUIDField(widget=forms.HiddenInput)


class PlanConfirmForm(OperationCreateForm):
    schedule_version = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)


class PlanSlotForm(forms.Form):
    schedule_version = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)


class PlanRescheduleForm(PlanSlotForm):
    date = date_field("Новая дата")


class OperationEditForm(OperationForm):
    version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class VersionForm(forms.Form):
    version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


WEEKDAYS = [
    "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"
]


class PlanForm(forms.ModelForm):
    kind = forms.ChoiceField(
        label="Вид операции",
        choices=[
            (kind.value, kind.label) for kind in (Operation.Kind.EXPENSE, Operation.Kind.INCOME)
        ],
    )
    amount = amount_field()
    category = category_field(required=False)
    income_type = income_type_field(required=False)
    payment_method = payment_method_field(required=False)
    start_date = date_field(
        "Дата начала", help_text="Для годового повторения месяц и число берутся из этой даты."
    )
    end_date = date_field("Дата окончания", required=False)
    weekday = forms.TypedChoiceField(
        label="День недели",
        choices=[("", "Выберите день"), *enumerate(WEEKDAYS)],
        coerce=int,
        empty_value=None,
        required=False,
    )
    month_days = forms.CharField(
        label="Числа месяца",
        required=False,
        help_text="Укажите числа через запятую, например 10, 25.",
    )
    workday_shift = forms.ChoiceField(
        label="Перенос с нерабочего дня",
        choices=[("", "По умолчанию"), *PlanRule.WorkdayShift.choices],
        required=False,
        help_text="Для зарплаты по умолчанию выбирается предыдущий рабочий день.",
    )

    class Meta:
        model = PlanRule
        fields = [
            "title", "kind", "amount", "category", "income_type", "payment_method",
            "frequency", "start_date", "weekday", "month_days", "end_date", "workday_shift",
        ]
        labels = {
            "title": "Название",
            "frequency": "Периодичность",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        set_catalog_choices(self, self.instance)
        self.initial["month_days"] = ", ".join(map(str, self.instance.month_days))

    def clean(self):
        data = super().clean()
        kind = data.get("kind")
        if kind == Operation.Kind.EXPENSE:
            data["income_type"] = None
            if not data.get("category"):
                self.add_error("category", "Выберите категорию расхода.")
        elif kind == Operation.Kind.INCOME:
            data["category"] = None
            income_type = data.get("income_type")
            if not income_type:
                self.add_error("income_type", "Выберите вид дохода.")

        if data.get("workday_shift") == "":
            income_type = data.get("income_type")
            # A form opened before the update can still submit the old checkbox.
            legacy_shift = self.data.get(self.add_prefix("previous_workday")) == "on"
            if legacy_shift or (income_type and income_type.previous_workday):
                data["workday_shift"] = PlanRule.WorkdayShift.PREVIOUS
            else:
                data["workday_shift"] = PlanRule.WorkdayShift.NONE

        frequency = data.get("frequency")
        if frequency == PlanRule.Frequency.WEEKLY:
            if data.get("weekday") is None:
                self.add_error("weekday", "Выберите день недели.")
        else:
            data["weekday"] = None
        if frequency == PlanRule.Frequency.MONTHLY:
            try:
                days = sorted({int(item.strip()) for item in data.get("month_days", "").split(",")})
                if not all(1 <= day <= 31 for day in days):
                    raise ValueError
                data["month_days"] = days
            except ValueError:
                self.add_error("month_days", "Укажите одно или несколько чисел от 1 до 31.")
        else:
            data["month_days"] = []

        start, end = data.get("start_date"), data.get("end_date")
        if frequency == PlanRule.Frequency.ONCE:
            data["end_date"] = None
        elif start and end and end < start:
            self.add_error("end_date", "Дата окончания должна быть не раньше даты начала.")
        return data

    def rule_data(self):
        return {field: self.cleaned_data[field] for field in self.Meta.fields}


class PlanCreateForm(PlanForm):
    submission_id = forms.UUIDField(widget=forms.HiddenInput)


class CategoryForm(forms.ModelForm):
    duplicate_name_message = "Категория с таким названием уже есть на этом уровне."

    class Meta:
        model = Category
        fields = ["name", "parent"]
        labels = {
            "name": "Название",
            "parent": "Основная категория",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        parent = self.fields["parent"]
        parent.queryset = Category.objects.filter(parent__isnull=True)
        parent.empty_label = "Основная категория первого уровня"
        if self.instance.pk and not self.instance.parent_id:
            parent.disabled = True
            parent.widget = forms.HiddenInput()
        else:
            parent.required = bool(self.instance.parent_id or self.initial.get("parent"))
            if parent.required:
                parent.empty_label = "Выберите основную категорию"

    def clean(self):
        data = super().clean()
        name = data.get("name")
        if name and "parent" in data:
            same_name = Category.objects.filter(name=name, parent=data["parent"])
            if same_name.exclude(pk=self.instance.pk).exists():
                self.add_error("name", self.duplicate_name_message)
        return data


CATALOG_DUPLICATE_NAME = "Запись с таким названием уже есть."


class IncomeTypeForm(forms.ModelForm):
    class Meta:
        model = IncomeType
        fields = ["name"]
        labels = {"name": "Название"}
        error_messages = {"name": {"unique": CATALOG_DUPLICATE_NAME}}


class PaymentMethodForm(forms.ModelForm):
    class Meta:
        model = PaymentMethod
        fields = ["name", "kind"]
        labels = {"name": "Название", "kind": "Тип"}
        error_messages = {"name": {"unique": CATALOG_DUPLICATE_NAME}}


class FamilyMemberForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        labels = {"username": "Имя пользователя"}
        help_texts = {"username": ""}
