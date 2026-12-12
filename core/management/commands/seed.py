import os

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    @transaction.atomic
    def handle(self, **options):
        for name in ("manager1", "manager2", "lead"):
            if User.objects.filter(username=name).exists():
                continue
            password = os.getenv(name.upper() + "_PASSWORD")
            if not password:
                raise CommandError(f"Missing password for {name}")
            role = "Руководитель" if name == "lead" else "Менеджер"
            group, _ = Group.objects.get_or_create(name=role)
            User.objects.create_user(name, password=password).groups.add(group)
