from calendar import monthrange
from datetime import date

from django.db import migrations

from ledger.business_calendar import previous_workday


def recover_schedule(rule, slot):
    year, month, day = map(int, slot.split("-"))
    last_day = monthrange(year, month)[1]
    nominal = date(year, month, min(day, last_day))
    if nominal < rule.start_date or (rule.end_date and nominal > rule.end_date):
        return None
    if rule.effective_from and nominal < rule.effective_from:
        return None
    if rule.effective_through and nominal > rule.effective_through:
        return None
    matches = {
        "once": nominal == rule.start_date and day == nominal.day,
        "weekly": nominal.weekday() == rule.weekday and day == nominal.day,
        "monthly": day in rule.month_days,
        "yearly": month == rule.start_date.month and day == rule.start_date.day,
    }
    if not matches.get(rule.frequency):
        return None
    return previous_workday(nominal)[0] if rule.previous_workday or day > last_day else nominal


def migrate_existing(apps, schema_editor):
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Member = apps.get_model("ledger", "FamilyMember")
    group = Group.objects.using(using).filter(name="Участники семейного бюджета").first()
    if group:
        Member.objects.using(using).bulk_create([
            Member(user_id=pk, role="admin") for pk in group.user_set.values_list("pk", flat=True)
        ], ignore_conflicts=True)

    Outcome = apps.get_model("ledger", "PlanOutcome")
    Rule = apps.get_model("ledger", "PlanRule")
    for outcome in Outcome.objects.using(using).exclude(operation=None).select_related("operation").iterator():
        outcome.confirmed = True
        for rule in Rule.objects.using(using).filter(plan_id=outcome.plan_id, kind=outcome.operation.kind).order_by("-pk"):
            scheduled = recover_schedule(rule, outcome.slot)
            if scheduled:
                outcome.rule_id = rule.pk
                outcome.scheduled_date = scheduled
                break
        outcome.save(using=using, update_fields=["confirmed", "rule", "scheduled_date"])


class Migration(migrations.Migration):
    dependencies = [("ledger", "0006_release_03")]
    operations = [migrations.RunPython(migrate_existing, migrations.RunPython.noop)]
