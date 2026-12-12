import os

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    @transaction.atomic
    def handle(self, **options):
        group, _ = Group.objects.get_or_create(name="Менеджер")
        for name in ("manager1", "manager2", "lead"):
            user = User.objects.filter(username=name).first()
            if user is None:
                password = os.getenv(name.upper() + "_PASSWORD")
                if not password:
                    raise CommandError(f"Missing password for {name}")
                user = User.objects.create_user(name, password=password)
            user.groups.remove(*user.groups.filter(name="Руководитель"))
            user.groups.add(group)
