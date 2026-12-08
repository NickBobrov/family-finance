import uuid

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.forms import model_to_dict
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .balance_forms import PaymentBalanceForm, TransferCreateForm, TransferEditForm
from .balances import balance_methods, balance_reading, with_movements
from .forms import VersionForm
from .members import family_edit_required, family_required
from .models import AuditEvent, BudgetDay, PaymentBalance, PaymentMethod, PaymentTransfer, catalog_revision
from .operations import form_success, lock_day, require_open_days
from .reporting import ZERO


BALANCE_GROUPS = (
    (PaymentMethod.Kind.CASH, "Наличные"),
    (PaymentMethod.Kind.DEBIT, "Дебетовые карты"),
    (PaymentMethod.Kind.CREDIT, "Кредитные карты"),
)


@never_cache
@family_required
@require_safe
def balances(request):
    today = timezone.localdate()
    visible = PaymentMethod.objects.filter(Q(active=True) | Q(balance__isnull=False))
    rows = [balance_reading(method) for method in balance_methods(visible, today)]
    tracked = [row for row in rows if row["tracked"]]
    groups = []
    for kind, title in BALANCE_GROUPS:
        group_rows = [row for row in rows if row["method"].kind == kind]
        if group_rows:
            groups.append({
                "title": title, "rows": group_rows,
                "subtotal": sum((row["available"] for row in group_rows if row["tracked"]), ZERO),
                "show_subtotal": sum(row["tracked"] for row in group_rows) > 1,
            })
    transfers = PaymentTransfer.objects.select_related("source", "destination").annotate(
        day_closed=Exists(BudgetDay.objects.filter(date=OuterRef("date"), closed=True)),
    )
    return render(request, "ledger/balances.html", {
        "groups": groups,
        "method_count": len(rows),
        "tracked_count": len(tracked),
        "own_total": sum((row["own"] for row in tracked), ZERO),
        "credit_total": sum((row["credit"] for row in tracked), ZERO),
        "debt_total": sum((row["debt"] for row in tracked), ZERO),
        "transfers": Paginator(transfers, 20).get_page(request.GET.get("page")),
    })


def _balance_revision(method, day):
    balance = getattr(method, "balance", None)
    return catalog_revision(method, method.kind, balance.version if balance else 0, day)


def _balance_snapshot(reading):
    if not reading["tracked"]:
        return {}
    if reading["limit"] is not None:
        return {
            "Доступно на карте": f'{reading["available"]:.2f} ₽',
            "Кредитный лимит": f'{reading["limit"]:.2f} ₽',
            "Задолженность": f'{reading["debt"]:.2f} ₽',
        }
    return {"Остаток": f'{reading["available"]:.2f} ₽'}


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def balance_set(request, pk):
    today = timezone.localdate()
    methods = balance_methods(PaymentMethod.objects.all(), today)
    method = get_object_or_404(methods, pk=pk)
    balance = getattr(method, "balance", None)
    revision = _balance_revision(method, today)
    form = PaymentBalanceForm(
        request.POST if request.method == "POST" else None, method=method,
        initial={"revision": revision, "submission_id": uuid.uuid4(),
                 "credit_limit": balance.credit_limit if balance else None},
    )
    status = 200
    if form.is_valid():
        with transaction.atomic():
            lock_day(today)
            get_object_or_404(PaymentMethod.objects.select_for_update(no_key=True), pk=pk)
            method = methods.get(pk=pk)
            balance = getattr(method, "balance", None)
            data = form.cleaned_data
            if balance and balance.submission_id == data["submission_id"]:
                return form_success(request, reverse("ledger:balances"))
            revision = _balance_revision(method, today)
            if data["revision"] == revision:
                before = _balance_snapshot(balance_reading(method))
                today_movements = with_movements(PaymentMethod.objects.filter(pk=pk), today, today)
                movement = today_movements.values_list("movement", flat=True).get()
                limit = data.get("credit_limit")
                # The amount entered already includes journal entries recorded for today.
                balance, _ = PaymentBalance.objects.update_or_create(
                    payment_method=method,
                    defaults={
                        "starts_on": today, "credit_limit": limit,
                        "opening_amount": data["amount"] - (limit or ZERO) - movement,
                        "version": balance.version + 1 if balance else 1, "submission_id": data["submission_id"],
                    },
                )
                method.balance = balance
                method.movement = movement
                AuditEvent.objects.create(
                    actor=request.user, action=AuditEvent.Action.BALANCE_SET, day=today, subject=method.name,
                    before=before, after=_balance_snapshot(balance_reading(method)),
                )
                messages.success(request, "Остаток сохранён.")
                return form_success(request, reverse("ledger:balances"))
        draft = request.POST.copy()
        draft["revision"] = revision
        draft["submission_id"] = uuid.uuid4()
        form = PaymentBalanceForm(draft, method=method)
        form.add_error(None, "Условия сверки изменились. Проверьте текущий остаток и введённую сумму.")
        status = 409
    return render(request, "ledger/balance_form.html", {
        "form": form, "method": method, "reading": balance_reading(method),
    }, status=status)


def _transfer_snapshot(record):
    return {
        "Дата": record.date.isoformat(),
        "Откуда": str(record.source),
        "Куда": str(record.destination),
        "Сумма": f"{record.amount:.2f} ₽",
        "Комментарий": record.comment or "—",
    }


def _audit_transfer(actor, action, record, *, before=None, after=None):
    AuditEvent.objects.create(
        actor=actor, action=action, subject=f"{record.source} → {record.destination}", day=record.date,
        before=before or {}, after=after or {},
    )


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def transfer_create(request):
    form = TransferCreateForm(
        request.POST if request.method == "POST" else None,
        initial={"date": timezone.localdate(), "submission_id": uuid.uuid4(), "destination": request.GET.get("to")},
    )
    if form.is_valid():
        data = form.transfer_data()
        submission = form.cleaned_data["submission_id"]
        attempts = PaymentTransfer.objects.filter(submission_id=submission)
        try:
            with transaction.atomic():
                if not attempts.exists():
                    # Check again under the day lock in case another request saved this form.
                    day = lock_day(data["date"])
                    if day.closed and not attempts.exists():
                        require_open_days(data["date"])
                    transfer, created = PaymentTransfer.objects.get_or_create(submission_id=submission, defaults=data)
                    if created:
                        _audit_transfer(request.user, AuditEvent.Action.TRANSFER_CREATED, transfer, after=_transfer_snapshot(transfer))
                messages.success(request, "Перевод сохранён.")
                return form_success(request, reverse("ledger:balances"))
        except ValidationError as error:
            form.add_error(None, error)
    return render(request, "ledger/transfer_form.html", {"form": form, "title": "Перевести между своими средствами"})


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def transfer_edit(request, pk, *, remove=False):
    transfers = PaymentTransfer.objects.select_related("source", "destination")
    record = transfers.filter(pk=pk).first()
    if record is None and request.method == "GET":
        raise Http404
    fields = ("date", "source", "destination", "amount", "comment")
    initial = {**model_to_dict(record, fields=fields), "version": record.version} if record else {}
    form_class = VersionForm if remove else TransferEditForm
    form = form_class(request.POST if request.method == "POST" else None, initial=initial)
    status = 200 if record else 409
    conflict = False
    if record and form.is_valid():
        try:
            with transaction.atomic():
                current = transfers.select_for_update(of=("self",)).filter(pk=pk).first()
                if current and current.version == form.cleaned_data["version"]:
                    before = _transfer_snapshot(current)
                    if remove:
                        require_open_days(current.date)
                        _audit_transfer(request.user, AuditEvent.Action.TRANSFER_DELETED, current, before=before)
                        current.delete()
                        messages.success(request, "Перевод удалён.")
                    else:
                        data = form.transfer_data()
                        require_open_days(current.date, data["date"])
                        for field, value in data.items():
                            setattr(current, field, value)
                        current.version += 1
                        current.save(update_fields=[*data, "version"])
                        _audit_transfer(request.user, AuditEvent.Action.TRANSFER_UPDATED, current,
                                        before=before, after=_transfer_snapshot(current))
                        messages.success(request, "Перевод изменён.")
                    return form_success(request, reverse("ledger:balances"))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            record = transfers.filter(pk=pk).first()
            status = 409
            conflict = True
            if record:
                draft = request.POST.copy()
                draft["version"] = record.version
                form = form_class(draft)
    return render(request, "ledger/transfer_form.html", {
        "form": form, "title": "Удалить перевод" if remove else "Изменить перевод",
        "record": record, "remove": remove, "conflict": conflict, "gone": record is None,
    }, status=status)
