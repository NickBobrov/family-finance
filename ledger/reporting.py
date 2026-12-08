from collections import defaultdict
from decimal import Decimal

from .models import Operation

ZERO = Decimal("0.00")


def _series(groups):
    rows = [{"label": label, "amount": amount} for label, amount in groups.items()]
    return sorted(rows, key=lambda row: (-row["amount"], row["label"]))


def summarize(operations):
    expenses = defaultdict(lambda: ZERO)
    incomes = defaultdict(lambda: ZERO)
    has_operations = False
    category_ids = {}
    income_ids = {}
    for operation in operations:
        has_operations = True
        if operation.kind == Operation.Kind.INCOME:
            incomes[operation.income_type.name] += operation.amount
            income_ids[operation.income_type.name] = operation.income_type_id
        else:
            category = operation.category.parent or operation.category
            amount = -operation.amount if operation.kind == Operation.Kind.REFUND else operation.amount
            expenses[category.name] += amount
            category_ids[category.name] = category.pk

    income_total = sum(incomes.values(), ZERO)
    expense_total = sum(expenses.values(), ZERO)
    return {
        "income": income_total,
        "expenses": expense_total,
        "difference": income_total - expense_total,
        "income_rows": _series(incomes),
        "expense_rows": _series(expenses),
        "category_ids": category_ids,
        "income_ids": income_ids,
        "has_operations": has_operations,
    }


def summarize_plan(items):
    expenses = defaultdict(lambda: ZERO)
    income = ZERO
    for item in items:
        rule = item.rule
        if rule.kind == Operation.Kind.INCOME:
            income += rule.amount
        elif rule.category_id:
            expenses[rule.category.parent_id or rule.category_id] += rule.amount
    total = sum(expenses.values(), ZERO)
    return {"income": income, "expenses": total, "difference": income - total, "category_amounts": expenses}
