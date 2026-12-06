from django.db import migrations

INCOME_TYPES = (
    "Зарплата",
    "Премия",
    "Подработка",
    "Пособия и пенсии",
    "Доход от аренды",
    "Проценты и дивиденды",
    "Денежные подарки",
    "Продажа вещей",
    "Прочие доходы",
)


def seed_income_types(apps, schema_editor):
    income_types = apps.get_model("ledger", "IncomeType").objects.using(schema_editor.connection.alias)
    for name in INCOME_TYPES:
        income_types.get_or_create(name=name, defaults={"previous_workday": name == "Зарплата"})


class Migration(migrations.Migration):
    dependencies = [("ledger", "0004_incometype_plan_planoutcome_planrule_category_active_and_more")]
    operations = [migrations.RunPython(seed_income_types, migrations.RunPython.noop)]
