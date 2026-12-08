import csv
import uuid
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import DayForm, JournalForm, OperationCreateForm, OperationEditForm, VersionForm
from .members import family_admin_required, family_edit_required, family_required
from .models import AuditEvent, BudgetDay, Operation
from .operations import (
    audit_operation, create_operation, form_success, lock_day, lock_operation,
    operation_snapshot, refunded_amount, require_open_days, validate_amount,
)
from .planning import planned_operations
from .reporting import summarize

NOUNS = {
    Operation.Kind.EXPENSE: "расход",
    Operation.Kind.INCOME: "доход",
    Operation.Kind.REFUND: "возврат",
}


def journal_url(day):
    return f"{reverse('ledger:expense-list')}?date={day.isoformat()}"


def operations_with_catalogs():
    return Operation.objects.select_related("category__parent", "income_type", "payment_method", "purchase")


def journal_filters(query):
    data = query.copy()
    day = data.get("date", timezone.localdate().isoformat())
    data.setdefault("first", day)
    data.setdefault("last", data.get("first", day))
    return JournalForm(data)


def filtered_operations(filters):
    operations = operations_with_catalogs().filter(date__range=(filters["first"], filters["last"]))
    for field in ("kind", "income_type", "payment_method"):
        if filters.get(field):
            operations = operations.filter(**{field: filters[field]})
    if category := filters.get("category"):
        operations = operations.filter(Q(category=category) | Q(category__parent=category))
    return operations


def matching_plan(item, filters):
    rule = item.rule
    category = filters.get("category")
    return (
        (not filters.get("kind") or filters["kind"] == rule.kind)
        and (not category or category.pk in {rule.category_id, getattr(rule.category, "parent_id", None)})
        and (not filters.get("payment_method") or filters["payment_method"].pk == rule.payment_method_id)
        and (not filters.get("income_type") or filters["income_type"].pk == rule.income_type_id)
    )


@never_cache
@family_required
@require_safe
def expense_list(request):
    form = journal_filters(request.GET)
    first = last = day = timezone.localdate()
    records = Operation.objects.none()
    plans = []
    valid = form.is_valid()
    if valid:
        filters = form.cleaned_data
        first, last = filters["first"], filters["last"]
        day = first
        records = filtered_operations(filters)
        plans = [item for item in planned_operations(first, last) if matching_plan(item, filters)]
    totals = summarize(records.iterator())
    records = records.annotate(
        day_closed=Exists(BudgetDay.objects.filter(date=OuterRef("date"), closed=True)),
    ).prefetch_related("refunds")
    page = Paginator(records, 50).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    query_string = query.urlencode()
    single_day = valid and first == last
    return render(request, "ledger/expense_list.html", {
        "form": form, "day": day, "first": first, "last": last,
        "valid": valid, "single_day": single_day,
        "day_closed": single_day and BudgetDay.objects.filter(date=day, closed=True).exists(),
        "operations": page, "plans": plans, "total": totals["expenses"], "totals": totals,
        "query_string": query_string,
        "export_url": f"{reverse('ledger:journal-export')}?{query_string}",
    })


def spreadsheet_text(value):
    text = str(value or "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


@never_cache
@family_required
@require_safe
def journal_export(request):
    form = journal_filters(request.GET)
    if not form.is_valid():
        return HttpResponseBadRequest("Проверьте даты и фильтры журнала.")
    filters = form.cleaned_data
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="budget-{filters["first"]}-{filters["last"]}.csv"'
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Дата", "Вид", "Категория или вид дохода", "Платёжное средство", "Сумма, ₽", "Комментарий", "Исходная покупка"])
    for record in filtered_operations(filters).iterator():
        writer.writerow([
            record.date.isoformat(), record.get_kind_display(), spreadsheet_text(record.classification),
            spreadsheet_text(record.payment_method), f"{record.amount:.2f}".replace(".", ","),
            spreadsheet_text(record.comment), record.purchase_id or "",
        ])
    return response


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def operation_create(request, kind=Operation.Kind.EXPENSE, purchase_pk=None):
    today = timezone.localdate()
    date_form = DayForm(request.GET or None)
    day = date_form.cleaned_data["date"] if date_form.is_valid() else today
    fixed_date = today if kind == Operation.Kind.REFUND else None
    purchase = None
    initial = {"date": day, "submission_id": uuid.uuid4()}
    remaining = None
    if purchase_pk is not None:
        purchase = get_object_or_404(operations_with_catalogs(), pk=purchase_pk, kind=Operation.Kind.EXPENSE)
        remaining = purchase.amount - refunded_amount(purchase)
        initial.update(category=purchase.category_id, payment_method=purchase.payment_method_id, amount=remaining)
    form = OperationCreateForm(
        request.POST if request.method == "POST" else None, kind=kind, record=purchase,
        fixed_date=fixed_date, initial=initial,
    )
    if form.is_valid():
        try:
            record, created = create_operation(request.user, form.cleaned_data["submission_id"], form.operation_data(), purchase_pk)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Операция добавлена." if created else "Эта операция уже была сохранена.")
            return form_success(request, journal_url(record.date))
    return render(request, "ledger/expense_form.html", {
        "form": form, "title": f"Добавить {NOUNS[kind]}", "back_url": journal_url(day),
        "purchase": purchase, "remaining": remaining,
    })


def operation_initial(record):
    return {
        "date": record.date, "amount": record.amount, "category": record.category_id,
        "income_type": record.income_type_id, "payment_method": record.payment_method_id,
        "comment": record.comment, "version": record.version,
    }


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def expense_edit(request, pk):
    record = operations_with_catalogs().filter(pk=pk).first()
    if record is None and request.method == "GET":
        raise Http404
    kind = record.kind if record else request.POST.get("operation_kind", Operation.Kind.EXPENSE)
    if kind not in NOUNS:
        kind = Operation.Kind.EXPENSE
    form = OperationEditForm(
        request.POST if request.method == "POST" else None, kind=kind, record=record,
        initial=operation_initial(record) if record else {},
    )
    status = 200 if record else 409
    latest = None
    if record and form.is_valid():
        try:
            with transaction.atomic():
                current, purchase = lock_operation(pk)
                if current is not None and current.version == form.cleaned_data["version"]:
                    data = form.operation_data()
                    require_open_days(current.date, data["date"])
                    validate_amount(current, data["amount"], purchase)
                    before = operation_snapshot(current)
                    for field, value in data.items():
                        setattr(current, field, value)
                    current.version += 1
                    current.save(update_fields=[*data, "version"])
                    audit_operation(request.user, AuditEvent.Action.OPERATION_UPDATED, current, before=before, after=operation_snapshot(current))
                    messages.success(request, "Изменения сохранены.")
                    return form_success(request, journal_url(current.date))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            latest = operations_with_catalogs().filter(pk=pk).first()
            status = 409
            record = latest
            if latest is not None:
                retry = request.POST.copy()
                retry["version"] = latest.version
                form = OperationEditForm(retry, kind=kind, record=latest)
    day = record.date if record else timezone.localdate()
    return render(request, "ledger/expense_form.html", {
        "form": form, "title": f"Изменить {NOUNS[kind]}", "back_url": journal_url(day),
        "latest": latest, "gone": record is None, "purchase": record.purchase if record else None,
    }, status=status)


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def expense_delete(request, pk):
    record = operations_with_catalogs().filter(pk=pk).first()
    if record is None and request.method == "GET":
        raise Http404
    form = VersionForm(request.POST if request.method == "POST" else None, initial={"version": getattr(record, "version", None)})
    conflict = False
    if form.is_valid():
        try:
            with transaction.atomic():
                current, _ = lock_operation(pk)
                if current is not None and current.version == form.cleaned_data["version"]:
                    require_open_days(current.date)
                    audit_operation(request.user, AuditEvent.Action.OPERATION_DELETED, current, before=operation_snapshot(current))
                    day = current.date
                    current.delete()
                    messages.success(request, "Операция удалена.")
                    return redirect(journal_url(day))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            record = operations_with_catalogs().filter(pk=pk).first()
            conflict = True
            if record:
                form = VersionForm(initial={"version": record.version})
    day = record.date if record else timezone.localdate()
    return render(request, "ledger/expense_delete.html", {
        "record": record, "form": form, "conflict": conflict, "back_url": journal_url(day),
    }, status=409 if conflict else 200)


@never_cache
@family_admin_required
@require_POST
def change_day_status(request):
    form = DayForm(request.POST)
    action = request.POST.get("action")
    if not form.is_valid() or action not in {"close", "open"}:
        return HttpResponseBadRequest("Выберите день и действие.")
    day = form.cleaned_data["date"]
    closed = action == "close"
    with transaction.atomic():
        state = lock_day(day)
        if state.closed != closed:
            state.closed = closed
            state.save(update_fields=["closed"])
            AuditEvent.objects.create(
                actor=request.user, day=day,
                action=AuditEvent.Action.DAY_CLOSED if closed else AuditEvent.Action.DAY_OPENED,
            )
    messages.success(request, "День закрыт." if closed else "День открыт для исправлений.")
    return redirect(journal_url(day))


@never_cache
@family_required
@require_safe
def history(request):
    events = AuditEvent.objects.select_related("actor")
    filters = {}
    if day := request.GET.get("date"):
        date_form = DayForm({"date": day})
        if not date_form.is_valid():
            return HttpResponseBadRequest("Укажите дату истории.")
        events = events.filter(Q(day=date_form.cleaned_data["date"]) | Q(before__Дата=day))
        filters["date"] = day
    if operation := request.GET.get("operation"):
        if not operation.isascii() or not operation.isdecimal() or len(operation) > 18:
            return HttpResponseBadRequest("Укажите номер операции.")
        events = events.filter(operation_id=operation)
        filters["operation"] = operation
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    return render(request, "ledger/history.html", {"events": page, "filters": filters, "query_string": urlencode(filters)})
