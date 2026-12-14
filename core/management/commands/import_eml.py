from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.mail import ingest


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", type=Path, default=Path("samples/mail"))
        parser.add_argument("--mailbox")
        parser.add_argument("--folder")
        parser.add_argument("--uidvalidity", type=int)
        parser.add_argument("--uid", type=int)

    def handle(self, path, mailbox, folder, uidvalidity, uid, **options):
        delivery = (mailbox, folder, uidvalidity, uid)
        if any(x is not None for x in delivery):
            if not (
                path.is_file()
                and mailbox
                and folder
                and uid
                and uidvalidity
                and min(uid, uidvalidity) > 0
            ):
                raise CommandError("Укажите один файл, ящик, папку, UIDVALIDITY и UID.")
        else:
            delivery = None
        files = [path] if path.is_file() else sorted(path.glob("*.[eE][mM][lL]"))
        if not files:
            raise CommandError("Нет файлов .eml")
        errors = 0
        for index, file in enumerate(files, 1):
            try:
                ingest(
                    file.read_bytes(),
                    delivery,
                    outgoing=(folder or "").casefold() in ("sent", "отправленные"),
                )
            except (ValueError, LookupError, OSError):
                errors += 1
                self.stderr.write(f"Файл №{index} требует уточнения")
        if errors:
            raise CommandError(f"Пропущено файлов: {errors}")
        self.stdout.write(f"Обработано файлов: {len(files)}")
