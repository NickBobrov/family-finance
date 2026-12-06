from django.db import migrations

CATEGORIES = {
    "Продукты": ("Пятёрочка", "Перекрёсток", "Рынок"),
    "Алкоголь": ("Покупки в магазине", "Алкоголь в заведениях"),
    "Кино": ("Билеты", "Закуски в кинотеатре"),
    "Кафе": ("Гамбринус", "Кофе с собой"),
    "Рестораны": ("Семейный ужин", "Банкет"),
    "Фастфуд": ("KFC", "Доставка"),
    "Обучение": ("Школа", "Детский сад", "Кружки", "Репетиторы", "Учебные материалы"),
    "Уход за детьми": ("Няня", "Продлёнка"),
    "Одежда и обувь": ("Одежда", "Обувь", "Ремонт одежды и обуви"),
    "Жильё и ЖКУ": ("Аренда", "Коммунальные услуги", "Ремонт"),
    "Дом и быт": ("Бытовая химия", "Мебель", "Техника"),
    "Транспорт": ("Общественный транспорт", "Такси", "Топливо", "Парковка", "Обслуживание автомобиля"),
    "Здоровье": ("Аптека", "Приёмы врачей", "Обследования", "Стоматология"),
    "Связь и интернет": ("Мобильная связь", "Домашний интернет"),
    "Отдых и спорт": ("Театр", "Спортзал", "Хобби"),
    "Путешествия": ("Билеты", "Проживание", "Экскурсии"),
    "Подписки": ("Стриминг", "Программы и сервисы"),
    "Подарки": ("Дни рождения", "Праздники"),
    "Питомцы": ("Корм", "Ветеринар"),
    "Банковские расходы": ("Комиссии", "Проценты по кредитам"),
    "Прочее": (),
}


def seed_catalogs(apps, schema_editor):
    categories = apps.get_model("ledger", "Category").objects.using(schema_editor.connection.alias)
    payment_methods = apps.get_model("ledger", "PaymentMethod").objects.using(
        schema_editor.connection.alias
    )
    for name, child_names in CATEGORIES.items():
        parent, _ = categories.get_or_create(name=name, parent=None)
        for child_name in child_names:
            categories.get_or_create(name=child_name, parent=parent)

    payment_methods.get_or_create(name="Наличные RUB", defaults={"kind": "cash"})


class Migration(migrations.Migration):
    dependencies = [("ledger", "0001_initial")]
    operations = [migrations.RunPython(seed_catalogs, migrations.RunPython.noop)]
