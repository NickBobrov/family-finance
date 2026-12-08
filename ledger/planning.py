import re
from collections import defaultdict
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, timedelta

from django.db.models import Q

from .business_calendar import ONE_DAY, is_workday, next_workday, previous_workday
from .models import PlanAdjustment, PlanOutcome, PlanRule


@dataclass(frozen=True)
class PlannedOperation:
    rule: PlanRule
    slot: str
    date: date
    calendar_verified: bool
    schedule_version: int = 0
    original_date: date | None = None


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
    if rule.effective_from and nominal < rule.effective_from:
        return None
    if rule.effective_through and nominal > rule.effective_through:
        return None
    if missing_date or rule.workday_shift == PlanRule.WorkdayShift.PREVIOUS:
        day, verified = previous_workday(nominal)
    elif rule.workday_shift == PlanRule.WorkdayShift.NEXT:
        day, verified = next_workday(nominal)
    else:
        day, verified = nominal, True
    return PlannedOperation(rule, slot, day, verified)


def nominal_date(slot):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", slot):
        return None
    year, month, requested_day = map(int, slot.split("-"))
    if not (1 <= year <= 9999 and 1 <= month <= 12 and 1 <= requested_day <= 31):
        return None
    return date(year, month, min(requested_day, monthrange(year, month)[1]))


def base_occurrence(rule, slot):
    nominal = nominal_date(slot)
    if nominal is None:
        return None
    for candidate, anchor, missing_date in _slots(rule, nominal, nominal):
        if candidate == slot:
            return _occurrence(rule, slot, anchor, missing_date)
    return None


def adjusted(item, adjustment):
    if item and adjustment:
        return replace(item, date=adjustment.date, calendar_verified=True,
                       schedule_version=adjustment.version, original_date=item.date)
    return item


def occurrence_for_slot(rule, slot):
    item = base_occurrence(rule, slot)
    if item:
        return adjusted(item, PlanAdjustment.objects.filter(plan_id=rule.plan_id, slot=slot).first())
    return None


def carry_processed_slots(previous, current):
    if previous.frequency != current.frequency or current.frequency == PlanRule.Frequency.ONCE:
        return
    frequency = current.frequency
    removed = sorted(set(previous.month_days) - set(current.month_days))
    added = sorted(set(current.month_days) - set(previous.month_days))
    shifted_days = dict(zip(removed, added))
    for outcome in list(PlanOutcome.objects.filter(plan_id=previous.plan_id)):
        nominal = nominal_date(outcome.slot)
        if nominal is None or not any(slot == outcome.slot for slot, _, _ in _slots(previous, nominal, nominal)):
            continue
        if frequency == PlanRule.Frequency.MONTHLY:
            target = shifted_days.get(int(outcome.slot[-2:]))
            slot = f"{outcome.slot[:7]}-{target:02d}" if target else outcome.slot
        elif frequency == PlanRule.Frequency.WEEKLY:
            try:
                slot = (nominal + timedelta(days=current.weekday - nominal.weekday())).isoformat()
            except OverflowError:
                continue
        else:
            slot = f"{nominal.year:04d}-{current.start_date.month:02d}-{current.start_date.day:02d}"
        if slot != outcome.slot and base_occurrence(current, slot):
            PlanOutcome.objects.get_or_create(
                plan_id=current.plan_id, slot=slot, defaults={"original_id": outcome.original_id or outcome.pk},
            )


def planned_operations(first, last):
    # Nonworking dates on either side can shift into the requested period.
    nominal_first = first
    while nominal_first > date.min and not is_workday(nominal_first - ONE_DAY):
        nominal_first -= ONE_DAY
    nominal_last = last
    while nominal_last < date.max and not is_workday(nominal_last + ONE_DAY):
        nominal_last += ONE_DAY
    related_fields = ("category__parent", "income_type", "payment_method")
    rules = list(
        PlanRule.objects.filter(start_date__lte=nominal_last)
        .filter(Q(end_date__gte=nominal_first) | Q(end_date__isnull=True))
        .filter(Q(effective_from__lte=nominal_last) | Q(effective_from__isnull=True))
        .filter(Q(effective_through__gte=nominal_first) | Q(effective_through__isnull=True))
        .select_related(*related_fields)
    )
    plan_ids = {rule.plan_id for rule in rules}
    adjustments = {
        (change.plan_id, change.slot): change for change in PlanAdjustment.objects.filter(
            Q(plan_id__in=plan_ids) | Q(date__range=(first, last))
        )
    }
    moved_here = {key: change for key, change in adjustments.items() if first <= change.date <= last}
    moved_plan_ids = {key[0] for key in moved_here}
    existing = set(
        PlanOutcome.objects.filter(plan_id__in=plan_ids | moved_plan_ids).values_list("plan_id", "slot")
    )
    results = {}
    for rule in rules:
        for slot, nominal, missing_date in _slots(rule, nominal_first, nominal_last):
            key = (rule.plan_id, slot)
            if key in existing:
                continue
            item = adjusted(_occurrence(rule, slot, nominal, missing_date), adjustments.get(key))
            if item and first <= item.date <= last:
                results[key] = item

    remaining = moved_here.keys() - results.keys() - existing
    revisions = defaultdict(list)
    for rule in PlanRule.objects.filter(plan_id__in={key[0] for key in remaining}).select_related(*related_fields):
        revisions[rule.plan_id].append(rule)
    for plan_id, slot in remaining:
        for rule in revisions[plan_id]:
            item = base_occurrence(rule, slot)
            if item:
                results[plan_id, slot] = adjusted(item, moved_here[plan_id, slot])
                break
    return sorted(results.values(), key=lambda item: (item.date, item.rule.title, item.rule.pk, item.slot))


def planned_and_confirmed(first, last):
    yield from planned_operations(first, last)
    outcomes = PlanOutcome.objects.filter(confirmed=True, rule__isnull=False, scheduled_date__range=(first, last))
    for outcome in outcomes.select_related("rule__category__parent", "rule__income_type"):
        yield PlannedOperation(outcome.rule, outcome.slot, outcome.scheduled_date, True)
