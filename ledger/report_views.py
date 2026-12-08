from calendar import monthrange
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import PeriodForm, VersionForm, amount_field
from .journal_views import operations_with_catalogs
from .members import family_edit_required, family_required
from .models import Category, CategoryLimit
from .planning import planned_and_confirmed
from .reporting import ZERO, summarize, summarize_plan


def month_bounds(day):
    return day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])


def journal_drilldown(first, last, **filters):
    query = urlencode({"first": first, "last": last, **filters})
    return f"{reverse('ledger:expense-list')}?{query}"


@never_cache
@family_required
@require_safe
def report(request):
    first, last = month_bounds(timezone.localdate())
    initial = {"first": first, "last": last}
    form = PeriodForm(request.GET or None, initial=initial)
    context = {"form": form}
    if not form.is_bound or form.is_valid():
        if form.is_bound:
            first, last = form.cleaned_data["first"], form.cleaned_data["last"]
        totals = summarize(operations_with_catalogs().filter(date__range=(first, last)).iterator())
        plan = summarize_plan(planned_and_confirmed(first, last))
        expenses = [{**row, "url": journal_drilldown(first, last, category=totals["category_ids"][row["label"]])}
                    for row in totals["expense_rows"]]
        incomes = [{**row, "url": journal_drilldown(first, last, income_type=totals["income_ids"][row["label"]])}
                   for row in totals["income_rows"]]
        context.update(
            totals=totals, expenses=expenses, incomes=incomes,
            comparisons=[
                ("Доходы", plan["income"], totals["income"], totals["income"] - plan["income"]),
                ("Расходы", plan["expenses"], totals["expenses"], totals["expenses"] - plan["expenses"]),
                ("Разница", plan["difference"], totals["difference"], totals["difference"] - plan["difference"]),
            ],
        )
    return render(request, "ledger/report.html", context)


class MonthForm(forms.Form):
    month = forms.DateField(label="Месяц", input_formats=["%Y-%m"], widget=forms.DateInput(format="%Y-%m", attrs={"type": "month"}))


class LimitForm(forms.Form):
    category = forms.ModelChoiceField(label="Категория", queryset=Category.objects.filter(parent__isnull=True))
    amount = amount_field()
    version = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].disabled = editing


def limit_url(month):
    return f"{reverse('ledger:limits')}?month={month:%Y-%m}"


@never_cache
@family_required
@require_safe
def limits(request):
    month = timezone.localdate().replace(day=1)
    form = MonthForm(request.GET or None, initial={"month": month})
    rows = []
    if not form.is_bound or form.is_valid():
        month = form.cleaned_data["month"] if form.is_bound else month
        first, last = month_bounds(month)
        actual = summarize(operations_with_catalogs().filter(date__range=(first, last)).iterator())
        actual_by_name = {row["label"]: row["amount"] for row in actual["expense_rows"]}
        plan = summarize_plan(planned_and_confirmed(first, last))["category_amounts"]
        configured = {limit.category_id: limit for limit in CategoryLimit.objects.filter(month=month)}
        for category in Category.objects.filter(parent__isnull=True):
            limit = configured.get(category.pk)
            amount = actual_by_name.get(category.name, ZERO)
            rows.append({
                "category": category, "limit": limit, "actual": amount, "plan": plan[category.pk],
                "remaining": limit.amount - amount if limit else None,
                "url": journal_drilldown(first, last, category=category.pk),
            })
    return render(request, "ledger/limits.html", {"form": form, "month": month, "rows": rows})


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def limit_edit(request, pk=None):
    record = get_object_or_404(CategoryLimit, pk=pk) if pk is not None else None
    if record:
        month = record.month
        initial = {"category": record.category_id, "amount": record.amount, "version": record.version}
    else:
        month_form = MonthForm(request.GET or {"month": timezone.localdate().strftime("%Y-%m")})
        if not month_form.is_valid():
            return HttpResponseBadRequest("Выберите месяц для лимита.")
        month = month_form.cleaned_data["month"]
        initial = {"category": request.GET.get("category"), "version": 0}

    form = LimitForm(request.POST if request.method == "POST" else None, initial=initial, editing=record is not None)
    status = 200
    if form.is_valid():
        amount = form.cleaned_data["amount"]
        with transaction.atomic():
            if record:
                current = CategoryLimit.objects.select_for_update().filter(pk=record.pk).first()
                if current is None or current.version != form.cleaned_data["version"]:
                    if current:
                        retry = request.POST.copy()
                        retry["version"] = current.version
                        form = LimitForm(retry, initial=initial, editing=True)
                        form.add_error(None, f"Другой участник изменил лимит. Сейчас сохранено {current.amount:.2f} ₽.")
                    else:
                        form.add_error(None, "Лимит уже удалён.")
                    status = 409
                else:
                    current.amount = amount
                    current.version += 1
                    current.save(update_fields=["amount", "version"])
            else:
                _, created = CategoryLimit.objects.get_or_create(
                    category=form.cleaned_data["category"], month=month, defaults={"amount": amount},
                )
                if not created:
                    form.add_error("category", "У категории уже есть лимит на этот месяц. Откройте его из списка.")
        if not form.errors:
            messages.success(request, "Лимит сохранён.")
            return redirect(limit_url(month))
    return render(request, "ledger/limit_form.html", {"form": form, "month": month, "back_url": limit_url(month)}, status=status)


@never_cache
@family_edit_required
@require_POST
def limit_delete(request, pk):
    form = VersionForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Откройте актуальный список лимитов.")
    with transaction.atomic():
        current = get_object_or_404(CategoryLimit.objects.select_for_update(), pk=pk)
        month = current.month
        if current.version == form.cleaned_data["version"]:
            current.delete()
            messages.success(request, "Лимит удалён.")
        else:
            messages.error(request, "Лимит уже изменён другим участником.")
    return redirect(limit_url(month))
