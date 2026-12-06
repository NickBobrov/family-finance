from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("ledger", "0002_default_catalogs")]
    operations = [migrations.RenameModel("Expense", "Operation")]
