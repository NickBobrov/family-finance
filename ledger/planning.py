import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q

from .business_calendar import ONE_DAY, is_workday, previous_workday
from .models import PlanOutcome, PlanRule


@dataclass(frozen=True)
class PlannedOperation:
    rule: PlanRule
    slot: str
    date: date
    calendar_verified: bool


def _monthly_slots(rule, first, last):
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        days = rule.month_days
        if rule.frequency == PlanRule.Frequency.YEARLY:
            days = [rule.start_date.day] if month == rule.start_date.month else []
        last_day = monthrange(year, month)[1]
        for requested_day in days:
            nominal = date(year, month, min(requested_day, last_day))
            if first <= nominal <= last:
                # The requested number identifies the slot even when two payments land on one date.
                slot = f"{year:04d}-{month:02d}-{requested_day:02d}"
                yield slot, nominal, requested_day > last_day
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1


def _slots(rule, first, last):
    first = max(first, rule.start_date)
    if rule.end_date:
        last = min(last, rule.end_date)
    if first > last:
        return
    if rule.frequency == PlanRule.Frequency.ONCE:
        if first == rule.start_date:
            yield first.isoformat(), first, False
    elif rule.frequency == PlanRule.Frequency.WEEKLY:
        offset = (rule.weekday - first.weekday()) % 7
        for distance in range(offset, (last - first).days + 1, 7):
            nominal = first + timedelta(days=distance)
            yield nominal.isoformat(), nominal, False
    else:
        yield from _monthly_slots(rule, first, last)


def _occurrence(rule, slot, nominal, missing_date):
    shifted = missing_date or rule.previous_workday
    day, verified = previous_workday(nominal) if shifted else (nominal, True)
    if rule.effective_from and nominal < rule.effective_from:
        return None
    if rule.effective_through and nominal > rule.effective_through:
        return None
    return PlannedOperation(rule, slot, day, verified)


def occurrence_for_slot(rule, slot):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", slot):
        return None
    year, month, requested_day = map(int, slot.split("-"))
    if not (1 <= year <= 9999 and 1 <= month <= 12 and 1 <= requested_day <= 31):
        return None
    nominal = date(year, month, min(requested_day, monthrange(year, month)[1]))
    for candidate, anchor, missing_date in _slots(rule, nominal, nominal):
        if candidate == slot:
            return _occurrence(rule, slot, anchor, missing_date)
    return None


def planned_operations(first, last):
    # A payment on a later nonworking day can move back into the requested period.
    nominal_last = last
    while nominal_last < date.max and not is_workday(nominal_last + ONE_DAY):
        nominal_last += ONE_DAY
    rules = list(
        PlanRule.objects.filter(start_date__lte=nominal_last)
        .filter(Q(end_date__gte=first) | Q(end_date__isnull=True))
        .filter(Q(effective_from__lte=nominal_last) | Q(effective_from__isnull=True))
        .filter(Q(effective_through__gte=first) | Q(effective_through__isnull=True))
        .select_related("category__parent", "income_type", "payment_method")
    )
    existing = set(
        PlanOutcome.objects.filter(
            plan_id__in={rule.plan_id for rule in rules},
            slot__gte=first.isoformat(),
            slot__lte=f"{nominal_last.year:04d}-{nominal_last.month:02d}-31",
        ).values_list("plan_id", "slot")
    )
    results = []
    for rule in rules:
        for slot, nominal, missing_date in _slots(rule, first, nominal_last):
            if (rule.plan_id, slot) in existing:
                continue
            item = _occurrence(rule, slot, nominal, missing_date)
            if item and first <= item.date <= last:
                results.append(item)
    return sorted(results, key=lambda item: (item.date, item.rule.title, item.rule.pk, item.slot))
