from collections import defaultdict
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from hashlib import sha256
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, transaction

from core.mail import ingest
from statements.management.commands.import_statements import import_file
from statements.mxl import MxlColumnsError

from .import_invoices import OUTGOING, store


def read_mail(path, attachments):
    raw = path.read_bytes()
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    if not any(mail.get(field) for field in ("From", "To", "Message-ID")):
        raise ValueError
    msg = ingest(
        raw, outgoing=parseaddr(str(mail.get("From", "")))[1].lower() in OUTGOING
    )
    if msg.sender.lower() in OUTGOING:
        hashes = {
            sha256(part.get_payload(decode=True) or b"").hexdigest()
            for part in mail.walk()
            if not part.is_multipart()
        }
        for digest in hashes:
            attachments[digest].add(msg)


class Command(BaseCommand):
    help = "Импорт писем, счетов и выписок с отдельной транзакцией на файл"
    formats = {
        "mail": (".eml",),
        "invoices": (".pdf",),
        "statements": (".xlsx", ".mxl"),
    }

    def add_arguments(self, parser):
        for kind in self.formats:
            parser.add_argument(f"--{kind}-dir", required=True, type=Path)

    def handle(self, **options):
        attachments = defaultdict(set)
        files = {}
        for kind in self.formats:
            folder = options[kind + "_dir"]
            if not folder.is_dir():
                raise CommandError(f"Нет каталога --{kind}-dir")
            files[kind] = sorted(
                p
                for p in folder.iterdir()
                if p.is_file() and not p.is_symlink() and not p.name.startswith(".")
            )
        for kind, extensions in self.formats.items():
            ok = 0
            for index, path in enumerate(files[kind], 1):
                reason = "неподдерживаемый формат"
                try:
                    if path.suffix.lower() not in extensions:
                        raise ValueError
                    reason = "файл не распознан"
                    with transaction.atomic():
                        if kind == "mail":
                            read_mail(path, attachments)
                        elif kind == "invoices":
                            digest = sha256(path.read_bytes()).hexdigest()
                            store(
                                path, digest, attachments[digest], require_number=True
                            )
                        else:
                            import_file(path)
                    ok += 1
                except OperationalError:
                    raise
                except Exception as error:
                    # File names and parser exceptions can include client details.
                    if isinstance(error, MxlColumnsError):
                        reason = str(error)
                    token = sha256(path.name.encode()).hexdigest()[:12]
                    self.stderr.write(
                        f"Пропущен {kind} №{index} [{token}] — {reason} ({type(error).__name__})"
                    )
            self.stdout.write(f"{kind}: обработано {ok} из {len(files[kind])}")
