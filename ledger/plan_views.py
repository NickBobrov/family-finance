import uuid
from calendar import Calendar, monthrange
from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Min, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .business_calendar import EXTRA_DAYS_OFF, ONE_DAY, is_workday, previous_workday
from .forms import PeriodForm, PlanConfirmForm, PlanCreateForm, PlanForm, PlanRescheduleForm, PlanSlotForm
from .journal_views import journal_url
from .members import family_edit_required, family_required
from .models import AuditEvent, Operation, Plan, PlanAdjustment, PlanOutcome, PlanRule
from .operations import create_operation, form_success
from .planning import carry_processed_slots, occurrence_for_slot, planned_operations


@never_cache
@family_required
@require_safe
def plan_list(request):
    today = timezone.localdate()
    earliest = PlanRule.objects.aggregate(first=Min("start_date"))["first"]
    first, _ = previous_workday(min(today, earliest or today))
    initial = {"first": first, "last": today + timedelta(days=30)}
    form = PeriodForm(request.GET or None, initial=initial)
    if form.is_bound and not form.is_valid():
        items = []
    else:
        period = form.cleaned_data if form.is_bound else initial
        items = planned_operations(period["first"], period["last"])
    current_rules = (
        PlanRule.objects.filter(effective_through__isnull=True)
        .exclude(frequency=PlanRule.Frequency.ONCE)
        .order_by("title", "pk")
    )
    week_end = today + timedelta(days=7)
    groups = [
        ("Просрочено", [item for item in items if item.date < today]),
        ("Сегодня", [item for item in items if item.date == today]),
        ("Ближайшие 7 дней", [item for item in items if today < item.date <= week_end]),
        ("Позже", [item for item in items if item.date > week_end]),
    ]
    return render(request, "ledger/plan_list.html", {
        "items": items, "groups": groups, "form": form,
        "rules": current_rules.filter(Q(end_date__gte=today) | Q(end_date__isnull=True)),
        "ended_rules": current_rules.filter(end_date__lt=today),
    })


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_create(request):
    form = PlanCreateForm(
        request.POST if request.method == "POST" else None,
        initial={"start_date": timezone.localdate(), "submission_id": uuid.uuid4()},
    )
    if form.is_valid():
        with transaction.atomic():
            plan, created = Plan.objects.get_or_create(submission_id=form.cleaned_data["submission_id"])
            if created:
                PlanRule.objects.create(plan=plan, **form.rule_data())
        messages.success(request, "Плановая операция сохранена.")
        return redirect("ledger:plan-list")
    return render(request, "ledger/plan_form.html", {"form": form, "title": "Добавить плановую операцию"})


def _replace_rule(rule, form=None):
    today = timezone.localdate()
    with transaction.atomic():
        plan = Plan.objects.select_for_update().get(pk=rule.plan_id)
        previous = PlanRule.objects.filter(pk=rule.pk, effective_through__isnull=True).first()
        if previous is None:
            return False
        previous.effective_through = today - ONE_DAY
        previous.save(update_fields=["effective_through"])
        if form is not None:
            replacement = PlanRule.objects.create(plan=plan, effective_from=today, **form.rule_data())
            carry_processed_slots(previous, replacement)
    return True


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_edit(request, rule_pk):
    rule = get_object_or_404(PlanRule.objects.exclude(frequency=PlanRule.Frequency.ONCE), pk=rule_pk)
    form = PlanForm(request.POST if request.method == "POST" else None, instance=rule)
    if rule.effective_through is not None:
        return _rule_conflict(request, rule, form)
    if form.is_valid():
        once = form.cleaned_data["frequency"] == PlanRule.Frequency.ONCE
        if once and form.cleaned_data["start_date"] < timezone.localdate():
            form.add_error("start_date", "Для новой разовой операции выберите сегодняшнюю или будущую дату.")
        else:
            if not _replace_rule(rule, form):
                return _rule_conflict(request, rule, form)
            messages.success(request, "Правило обновлено для будущих сроков.")
            return redirect("ledger:plan-list")
    return render(request, "ledger/plan_form.html", {"form": form, "title": "Изменить правило"})


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_stop(request, rule_pk):
    rule = get_object_or_404(PlanRule.objects.exclude(frequency=PlanRule.Frequency.ONCE), pk=rule_pk)
    if request.method == "POST":
        if not _replace_rule(rule):
            return _conflict(request, "Это правило уже изменено или остановлено.")
        messages.success(request, "Повторение остановлено.")
        return redirect("ledger:plan-list")
    return render(request, "ledger/plan_stop.html", {"rule": rule})


def _rules():
    return PlanRule.objects.select_related("category__parent", "income_type", "payment_method")


def _conflict(request, message, form=None, item=None, latest_rule=None):
    return render(
        request,
        "ledger/plan_conflict.html",
        {"message": message, "form": form, "item": item, "latest_rule": latest_rule},
        status=409,
    )


def _rule_conflict(request, rule, form):
    latest = _rules().filter(plan_id=rule.plan_id, effective_through__isnull=True).first()
    return _conflict(request, "Это правило уже изменено или остановлено.", form, latest_rule=latest)


def _schedule_is_current(item, form):
    return item and item.schedule_version == (form.cleaned_data.get("schedule_version") or 0)


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_confirm(request, rule_pk, slot):
    rule = get_object_or_404(_rules(), pk=rule_pk)
    item = occurrence_for_slot(rule, slot)
    form = PlanConfirmForm(
        request.POST if request.method == "POST" else None,
        kind=rule.kind,
        record=rule,
        initial={
            "date": item.date if item else None,
            "amount": rule.amount,
            "category": rule.category_id,
            "income_type": rule.income_type_id,
            "payment_method": rule.payment_method_id,
            "comment": rule.title,
            "submission_id": uuid.uuid4(),
            "schedule_version": item.schedule_version if item else 0,
        },
    )
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            Plan.objects.select_for_update().get(pk=rule.plan_id)
            outcome = PlanOutcome.objects.select_related("operation", "original__operation").filter(
                plan_id=rule.plan_id, slot=slot
            ).first()
            submission = form.cleaned_data["submission_id"]
            if outcome:
                operation = (outcome.original or outcome).operation
                if operation and operation.submission_id == submission:
                    return form_success(request, journal_url(operation.date))
                return _conflict(request, "Другой участник уже обработал эту операцию.", form, item)
            latest = occurrence_for_slot(PlanRule.objects.get(pk=rule.pk), slot)
            if not _schedule_is_current(latest, form):
                return _conflict(request, "Плановая дата или правило изменились. Откройте актуальный срок.", form, latest)
            try:
                operation, created = create_operation(request.user, submission, form.operation_data())
            except ValidationError as error:
                form.add_error(None, error)
            else:
                if not created:
                    return _conflict(request, "Эта форма уже была отправлена.", form, item)
                PlanOutcome.objects.create(
                    plan_id=rule.plan_id, slot=slot, operation=operation,
                    rule=rule, scheduled_date=latest.date, confirmed=True,
                )
                messages.success(request, "Плановая операция подтверждена.")
                return form_success(request, journal_url(operation.date))

    if item is None or PlanOutcome.objects.filter(plan_id=rule.plan_id, slot=slot).exists():
        return _conflict(request, "Плановая операция уже обработана или её правило изменилось.", form, item)
    return render(
        request,
        "ledger/expense_form.html",
        {
            "form": form,
            "title": "Подтвердить операцию",
            "save_label": "Подтвердить",
            "item": item,
            "back_url": journal_url(item.date),
        },
    )


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_skip(request, rule_pk, slot):
    rule = get_object_or_404(_rules(), pk=rule_pk)
    item = occurrence_for_slot(rule, slot)
    form = PlanSlotForm(
        request.POST if request.method == "POST" else None,
        initial={"schedule_version": item.schedule_version if item else 0},
    )
    if form.is_valid():
        with transaction.atomic():
            Plan.objects.select_for_update().get(pk=rule.plan_id)
            item = occurrence_for_slot(PlanRule.objects.get(pk=rule.pk), slot)
            if not _schedule_is_current(item, form) or PlanOutcome.objects.filter(plan_id=rule.plan_id, slot=slot).exists():
                return _conflict(request, "Плановая операция уже обработана или её правило изменилось.")
            PlanOutcome.objects.create(plan_id=rule.plan_id, slot=slot, rule=rule, scheduled_date=item.date)
        messages.success(request, "Плановая операция удалена.")
        return redirect(journal_url(item.date))
    if item is None or PlanOutcome.objects.filter(plan_id=rule.plan_id, slot=slot).exists():
        return _conflict(request, "Плановая операция уже обработана или её правило изменилось.")
    return render(request, "ledger/plan_skip.html", {"item": item, "form": form, "back_url": journal_url(item.date)})


@never_cache
@family_edit_required
@require_http_methods(["GET", "POST"])
def plan_reschedule(request, rule_pk, slot):
    rule = get_object_or_404(_rules(), pk=rule_pk)
    item = occurrence_for_slot(rule, slot)
    form = PlanRescheduleForm(
        request.POST if request.method == "POST" else None,
        initial={"date": item.date, "schedule_version": item.schedule_version} if item else {},
    )
    if form.is_valid():
        with transaction.atomic():
            Plan.objects.select_for_update().get(pk=rule.plan_id)
            latest = occurrence_for_slot(PlanRule.objects.get(pk=rule.pk), slot)
            if not _schedule_is_current(latest, form) or PlanOutcome.objects.filter(plan_id=rule.plan_id, slot=slot).exists():
                return _conflict(request, "Плановый срок уже изменён или обработан.", form, latest)
            day = form.cleaned_data["date"]
            if day != latest.date:
                PlanAdjustment.objects.update_or_create(
                    plan_id=rule.plan_id, slot=slot, defaults={"date": day, "version": latest.schedule_version + 1},
                )
                AuditEvent.objects.create(
                    actor=request.user, action=AuditEvent.Action.PLAN_ADJUSTED, subject=rule.title, day=day,
                    before={"Дата": latest.date.isoformat()}, after={"Дата": day.isoformat()},
                )
        messages.success(request, "Плановый срок перенесён.")
        return redirect("ledger:plan-list")
    if item is None or PlanOutcome.objects.filter(plan_id=rule.plan_id, slot=slot).exists():
        return _conflict(request, "Плановый срок уже изменён или обработан.", form, item)
    return render(request, "ledger/plan_reschedule.html", {"item": item, "form": form})


@never_cache
@family_required
@require_safe
def calendar(request):
    try:
        first = date.fromisoformat(request.GET["month"] + "-01")
    except (KeyError, ValueError):
        first = timezone.localdate().replace(day=1)
    last = first.replace(day=monthrange(first.year, first.month)[1])
    items = planned_operations(first, last)
    actual = Operation.objects.filter(date__range=(first, last)).values("date").annotate(total=Count("pk"))
    actual_counts = {row["date"]: row["total"] for row in actual}
    plan_counts = {}
    for item in items:
        plan_counts[item.date] = plan_counts.get(item.date, 0) + 1
    weeks = []
    for week in Calendar().monthdayscalendar(first.year, first.month):
        cells = []
        for number in week:
            if number == 0:
                cells.append(None)
                continue
            day = first.replace(day=number)
            cells.append({
                "date": day, "url": journal_url(day), "is_workday": is_workday(day),
                "actual": actual_counts.get(day, 0), "planned": plan_counts.get(day, 0),
            })
        weeks.append(cells)
    return render(
        request,
        "ledger/calendar.html",
        {
            "month": first,
            "weeks": weeks,
            "items": items,
            "today": timezone.localdate(),
            "previous": (first - ONE_DAY).isoformat()[:7] if first > date.min else None,
            "following": (last + ONE_DAY).isoformat()[:7] if last < date.max else None,
            "calendar_verified": first.year in EXTRA_DAYS_OFF,
        },
    )
