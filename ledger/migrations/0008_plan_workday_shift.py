from django.db import migrations, models


def copy_workday_shift(apps, schema_editor):
    rules = apps.get_model("ledger", "PlanRule").objects.using(schema_editor.connection.alias)
    rules.filter(previous_workday=True).update(workday_shift="previous")


def restore_previous_workday(apps, schema_editor):
    rules = apps.get_model("ledger", "PlanRule").objects.using(schema_editor.connection.alias)
    rules.filter(workday_shift="previous").update(previous_workday=True)


class Migration(migrations.Migration):
    dependencies = [("ledger", "0007_existing_members_and_plans")]
    operations = [
        migrations.AddField(
            model_name="planrule",
            name="workday_shift",
            field=models.CharField(
                choices=[
                    ("none", "Не переносить"),
                    ("previous", "На предыдущий рабочий день"),
                    ("next", "На следующий рабочий день"),
                ],
                default="none",
                max_length=8,
            ),
        ),
        migrations.RunPython(copy_workday_shift, restore_previous_workday),
        migrations.RemoveField(model_name="planrule", name="previous_workday"),
    ]
