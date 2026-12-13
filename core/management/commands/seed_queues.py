from datetime import timedelta
from email.message import EmailMessage

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.mail import ingest
from core.models import Allocation, Invoice, Payment, ThreadMark, User


class Command(BaseCommand):
    help = "Добавить тестовые треды M5 в учебную базу"

    @transaction.atomic
    def handle(self, **options):
        for index, title in enumerate(
            [
                "Запрос цены",
                "Согласование",
                "Доставка",
                "Ожидаем оплату",
                "Самовывоз",
                "Закрывающие документы",
            ]
        ):
            key = f"DEMO-M5-{index}"
            msg = EmailMessage()
            msg["From"] = "client@example.test"
            msg["Message-ID"] = f"<{key}@example.test>"
            msg["Subject"] = f"[Демо] {title}"
            msg.set_content("Учебное письмо для проверки очередей.")
            t = ingest(msg.as_bytes()).thread
            if index == 0:
                continue
            bill, created = Invoice.objects.get_or_create(
                thread=t,
                number=key,
                defaults=dict(
                    issued=timezone.localdate()
                    - timedelta(days=5 if index == 3 else 1),
                    total=100,
                ),
            )
            if not created:
                continue
            if index == 1:
                for user in User.objects.all():
                    ThreadMark.objects.get_or_create(
                        user=user, thread=t, defaults=dict(waiting=True)
                    )
            if index in (2, 4, 5):
                payment = Payment.objects.create(bank_key=key, amount=100)
                Allocation.objects.create(
                    invoice=bill, payment=payment, amount=100, reason="Учебный пример"
                )
                t.carrier = index != 2
                t.save()
            if index == 5:
                bill.shipment_confirmed_at = timezone.now()
                bill.save()
