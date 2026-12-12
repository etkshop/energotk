import json
import re
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from openpyxl import load_workbook

from core.models import Payment
from statements.models import StatementRow

HEADERS = ("дата", "сумма", "плательщик", "инн", "назначение платежа")


def save_row(day, amount, payer, inn, purpose):
    if isinstance(day, datetime):
        day = day.date()
    if not isinstance(day, date):
        day = datetime.strptime(str(day).strip(), "%d.%m.%Y").date()
    amount = Payment._meta.get_field("amount").clean(
        str(amount).replace(" ", "").replace("\xa0", "").replace(",", "."), None
    )
    inn = str(inn).strip()
    if amount <= 0 or not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", inn):
        raise ValueError
    if not all(
        isinstance(s, str) and s.strip() and not s.startswith("=")
        for s in (payer, purpose)
    ):
        raise ValueError
    payer, purpose = payer.strip(), purpose.strip()
    key = json.dumps([day.isoformat(), format(amount, ".2f"), payer, inn, purpose])
    payment, created = Payment.objects.get_or_create(
        bank_key=sha256(key.encode()).hexdigest(),
        defaults=dict(paid_on=day, amount=amount, payer_inn=inn, purpose=purpose),
    )
    if created:
        StatementRow.objects.create(payment=payment, payer=payer)
    return int(created)


@transaction.atomic
def import_file(path):
    book = load_workbook(path, read_only=True)
    try:
        rows = book.active.iter_rows(values_only=True)
        headers = [str(x).strip().lower() for x in next(rows, ())]
        if any(headers.count(h) != 1 for h in HEADERS):
            raise CommandError("Проверьте заголовки выписки")
        columns = [headers.index(h) for h in HEADERS]
        count = 0
        for n, row in enumerate(rows, 2):
            if all(x is None for x in row):
                continue
            try:
                count += save_row(*(row[i] for i in columns))
            except (ValueError, ValidationError, IndexError):
                raise CommandError(
                    f"Строка {n} требует уточнения. Импорт файла отменён."
                ) from None
        return count
    finally:
        book.close()


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default="samples/statements")

    def handle(self, path, **options):
        source = Path(path)
        files = [source] if source.is_file() else sorted(source.glob("*.xlsx"))
        if not files:
            raise CommandError("Нет выписок .xlsx")
        for file in files:
            try:
                self.stdout.write(f"Новых платежей: {import_file(file)}")
            except (BadZipFile, OSError):
                raise CommandError("Не удалось прочитать выписку XLSX") from None
