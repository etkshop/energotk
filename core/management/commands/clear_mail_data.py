from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core import models as db
from core.outbox.models import Draft
from statements.models import PossibleDuplicate, Rejection, StatementRow


class Command(BaseCommand):
    help = "Очистить локальные данные пилота. Сначала остановите worker и сделайте резервную копию."

    def add_arguments(self, parser):
        parser.add_argument("--keep-users", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    @transaction.atomic
    def handle(self, keep_users, dry_run, **options):
        if not (dry_run or keep_users):
            raise CommandError("Используйте --dry-run или --keep-users.")
        tables = [
            PossibleDuplicate,
            Rejection,
            StatementRow,
            db.Allocation,
            db.Payment,
            db.Candidate,
            db.Document,
            db.InvoiceItem,
            db.Invoice,
            db.Reminder,
            db.Delivery,
            db.Part,
            db.MailFlag,
            db.Message,
            db.ThreadKey,
            db.MergeRequest,
            db.ThreadMark,
            db.Presence,
            db.Thread,
            db.Contact,
            db.Client,
            db.Action,
        ]
        for model in tables:
            self.stdout.write(f"{model.__name__}: {model.objects.count()}")
        drafts = Draft.objects.filter(reply__isnull=False)
        self.stdout.write(f"Будут отвязаны черновики: {drafts.count()}")
        if dry_run:
            return
        drafts.update(reply=None)
        db.Invoice.objects.filter(replaces__isnull=False).update(replaces=None)
        for model in tables:
            model.objects.all().delete()
        self.stdout.write("Очистка завершена. Пользователи и настройки сохранены.")
