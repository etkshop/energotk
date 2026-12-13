import json
import re
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from openpyxl import load_workbook

from core.models import Payment
from statements.models import PossibleDuplicate, StatementRow
from statements.mxl import MxlColumnsError, table_rows

HEADERS = ("дата", "сумма", "плательщик", "инн", "назначение платежа")


def save_row(day, amount, payer, inn, purpose, reference, origin):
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
    identity = [day.isoformat(), format(amount, ".2f"), payer, inn, purpose]
    if reference:
        identity.append(reference)
    key = json.dumps(identity)
    payment, created = Payment.objects.get_or_create(
        bank_key=sha256(key.encode()).hexdigest(),
        defaults=dict(paid_on=day, amount=amount, payer_inn=inn, purpose=purpose),
    )
    if created:
        StatementRow.objects.create(
            payment=payment, payer=payer, reference=reference, origin=origin
        )
    elif not reference and payment.statementrow.origin != origin:
        PossibleDuplicate.objects.get_or_create(
            original=payment.statementrow, origin=origin
        )
    return int(created)


def import_file(path):
    return import_bytes(path.read_bytes(), path.suffix.lower())


@transaction.atomic
def import_bytes(raw, extension):
    book = None
    try:
        if extension == ".mxl":
            rows = table_rows(raw, HEADERS)
        elif extension == ".xlsx":
            book = load_workbook(BytesIO(raw), read_only=True)
            rows = book.active.iter_rows(values_only=True)
        else:
            raise CommandError("Выберите .xlsx или .mxl")
        headers = [str(x).strip().lower() for x in next(rows, ())]
        if any(headers.count(h) != 1 for h in HEADERS):
            raise CommandError("Проверьте заголовки выписки")
        columns = [headers.index(h) for h in HEADERS]
        ids = [
            "уин",
            "номер платёжного документа",
            "номер платежного документа",
            "номер документа",
            "№ документа",
            "номер п/п",
        ]
        fingerprint = sha256(raw).hexdigest()
        count = 0
        for n, row in enumerate(rows, 2):
            if all(x is None for x in row):
                continue
            try:
                values = [row[headers.index(h)] for h in ids if h in headers]
                if any(isinstance(v, float) or str(v).startswith("=") for v in values):
                    raise ValueError
                reference = next(
                    (
                        str(v).strip()
                        for v in values
                        if v is not None and str(v).strip() not in ("", "0")
                    ),
                    "",
                )
                count += save_row(
                    *(row[i] for i in columns), reference, f"{fingerprint}:{n}"
                )
            except (ValueError, ValidationError, IndexError):
                raise CommandError(
                    f"Строка {n} требует уточнения. Импорт файла отменён."
                ) from None
        return count
    finally:
        if book:
            book.close()


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default="samples/statements")

    def handle(self, path, **options):
        source = Path(path)
        files = (
            [source]
            if source.is_file()
            else sorted(
                p
                for p in source.glob("*")
                if p.is_file() and p.suffix.lower() in (".xlsx", ".mxl")
            )
        )
        if not files:
            raise CommandError("Нет выписок .xlsx или .mxl")
        for file in files:
            try:
                self.stdout.write(f"Новых платежей: {import_file(file)}")
            except MxlColumnsError as error:
                self.stderr.write(str(error))
            except (BadZipFile, OSError):
                raise CommandError("Не удалось прочитать выписку") from None
