from django.core.management.base import BaseCommand
from django.db import transaction

from core.business import remember
from core.models import Message


class Command(BaseCommand):
    help = "Восстановить связи клиентов и исходящих PDF из локально сохранённой почты"

    def handle(self, **options):
        for pk in (
            Message.objects.order_by("pk").values_list("pk", flat=True).iterator()
        ):
            with transaction.atomic():
                msg = Message.objects.select_related("thread__client").get(pk=pk)
                remember(msg)
