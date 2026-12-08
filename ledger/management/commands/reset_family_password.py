from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ledger.members import FAMILY_GROUP
from ledger.models import AuditEvent, FamilyMember


class Command(BaseCommand):
    help = "Восстанавливает пароль участника при локальном доступе к приложению."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        member = FamilyMember.objects.select_related("user").filter(
            user__username=options["username"], user__groups__name=FAMILY_GROUP, user__is_active=True,
        ).first()
        if member is None:
            raise CommandError("Участник с доступом не найден.")
        with transaction.atomic():
            call_command("changepassword", member.user.get_username())
            AuditEvent.objects.create(action=AuditEvent.Action.PASSWORD_CHANGED, subject=member.user.get_username())
