from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections, transaction

from core.idle import Watchers
from core.mailboxes import sync_one
from core.models import Job
from core.outbox.worker import deliver_one


@transaction.atomic
def process_one():
    job = (
        Job.objects.select_for_update(skip_locked=True)
        .filter(status="pending")
        .exclude(kind="imap")
        .first()
    )
    if not job:
        return False
    # M0 supports only a database round-trip probe.
    job.status = "done" if job.kind == "ping" else "failed"
    job.save(update_fields=["status"])
    return True


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, once, **options):
        watchers = Watchers()
        while True:
            processed = deliver_one() or (once and sync_one()) or process_one()
            if once:
                return
            watchers.update()
            close_old_connections()
            if not processed:
                sleep(1)
