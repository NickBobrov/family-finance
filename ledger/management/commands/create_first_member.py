from getpass import getpass

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ledger.forms import FamilyMemberForm
from ledger.members import FAMILY_GROUP, enroll_member


class Command(BaseCommand):
    help = "Создаёт первого участника семейного бюджета."

    def handle(self, *args, **options):
        username = input("Имя пользователя: ").strip()
        password = getpass("Пароль: ")
        repeated_password = getpass("Повторите пароль: ")
        form = FamilyMemberForm(
            {
                "username": username,
                "password1": password,
                "password2": repeated_password,
            }
        )
        if not form.is_valid():
            raise CommandError(" ".join(error for errors in form.errors.values() for error in errors))

        with transaction.atomic():
            group, _ = Group.objects.select_for_update().get_or_create(name=FAMILY_GROUP)
            if group.user_set.exists():
                raise CommandError("Следующих участников можно добавить в разделе «Участники».")
            enroll_member(form, group)

        self.stdout.write(self.style.SUCCESS("Первый участник создан. Теперь можно войти."))
