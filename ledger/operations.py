from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import redirect

from .models import AuditEvent, BudgetDay, Operation


def lock_day(day):
    BudgetDay.objects.get_or_create(date=day)
    return BudgetDay.objects.select_for_update().get(date=day)


def require_open_days(*days):
    for day in sorted(set(days)):
        if lock_day(day).closed:
            raise ValidationError(f"День {day:%d.%m.%Y} закрыт. Администратор может открыть его для исправлений.")


def lock_operation(pk):
    purchase_id = Operation.objects.filter(pk=pk).values_list("purchase_id", flat=True).first()
    ids = [pk, purchase_id] if purchase_id else [pk]
    locked = {item.pk: item for item in Operation.objects.select_for_update().filter(pk__in=ids).order_by("pk")}
    return locked.get(pk), locked.get(purchase_id)


def refunded_amount(purchase, except_id=None):
    return purchase.refunds.exclude(pk=except_id).aggregate(amount=Sum("amount", default=Decimal("0")))["amount"]


def validate_amount(record, amount, purchase=None):
    if purchase and amount > purchase.amount - refunded_amount(purchase, getattr(record, "pk", None)):
        raise ValidationError({"amount": "Сумма превышает остаток к возврату по этой покупке."})
    if record and record.kind == Operation.Kind.EXPENSE and amount < refunded_amount(record):
        raise ValidationError({"amount": "Сумма покупки меньше уже оформленных возвратов."})


def operation_snapshot(record):
    return {
        "Дата": record.date.isoformat(),
        "Вид": record.get_kind_display(),
        "Сумма": f"{record.amount:.2f} ₽",
        "Категория или вид дохода": str(record.classification),
        "Платёжное средство": str(record.payment_method or "—"),
        "Комментарий": record.comment or "—",
        "Исходная покупка": str(record.purchase_id or "—"),
    }


def audit_operation(actor, action, record, *, before=None, after=None):
    AuditEvent.objects.create(
        actor=actor, action=action, subject=str(record.classification),
        day=record.date, operation_id=record.pk, before=before or {}, after=after or {},
    )


@transaction.atomic
def create_operation(actor, submission_id, data, purchase_id=None):
    existing = Operation.objects.filter(submission_id=submission_id).first()
    if existing:
        return existing, False

    purchase = None
    if purchase_id is not None:
        purchase = Operation.objects.select_for_update().filter(pk=purchase_id, kind=Operation.Kind.EXPENSE).first()
        if purchase is None:
            raise ValidationError("Исходная покупка удалена. Откройте журнал, чтобы выбрать покупку.")
        existing = Operation.objects.filter(submission_id=submission_id).first()
        if existing:
            return existing, False

    require_open_days(data["date"])
    validate_amount(None, data["amount"], purchase)
    record, created = Operation.objects.get_or_create(
        submission_id=submission_id, defaults={**data, "purchase": purchase},
    )
    if created:
        audit_operation(actor, AuditEvent.Action.OPERATION_CREATED, record, after=operation_snapshot(record))
    return record, created


def form_success(request, url):
    if request.headers.get("X-Budget-Form") == "1":
        return JsonResponse({"location": url})
    return redirect(url)
