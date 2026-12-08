from django.db.models import Case, F, OuterRef, Subquery, Sum, When
from django.db.models.functions import Coalesce

from .models import Operation, PaymentMethod, PaymentTransfer
from .reporting import ZERO


def _sum_for_method(records, field, amount):
    grouped = (
        records.filter(**{field: OuterRef("pk")})
        .order_by()
        .values(field)
        .annotate(total=Sum(amount))
        .values("total")
    )
    return Coalesce(Subquery(grouped), ZERO)


def with_movements(methods, first, last):
    # Calculate both sides of transfers and the journal in a single database snapshot.
    journal = Operation.objects.filter(date__range=(first, last))
    signed_amount = Case(When(kind=Operation.Kind.EXPENSE, then=-F("amount")), default=F("amount"))
    transfers = PaymentTransfer.objects.filter(date__range=(first, last))
    return methods.annotate(
        movement=(
            _sum_for_method(journal, "payment_method_id", signed_amount)
            + _sum_for_method(transfers, "destination_id", "amount")
            - _sum_for_method(transfers, "source_id", "amount")
        )
    )


def balance_reading(method):
    balance = getattr(method, "balance", None)
    is_credit = method.kind == PaymentMethod.Kind.CREDIT
    if balance is None or is_credit != (balance.credit_limit is not None):
        return {"method": method, "tracked": False}
    position = balance.opening_amount + method.movement
    if is_credit:
        return {
            "method": method,
            "tracked": True,
            "available": max(ZERO, balance.credit_limit + position),
            "own": max(ZERO, position),
            "credit": max(ZERO, balance.credit_limit + min(ZERO, position)),
            "debt": max(ZERO, -position),
            "limit": balance.credit_limit,
        }
    return {
        "method": method, "tracked": True, "available": position, "own": position,
        "credit": ZERO, "debt": ZERO, "limit": None,
    }


def balance_methods(methods, today):
    return with_movements(methods.select_related("balance"), OuterRef("balance__starts_on"), today)
