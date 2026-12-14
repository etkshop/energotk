from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from hashlib import sha256
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.invoices import parse
from core.mail import ingest
from core.models import Candidate, Document, Invoice, Message

OUTGOING = {"sales@energotk.ru", "etk2001@mail.ru"}


def sources(folder, targets):
    matches = {key: set() for key in targets}
    for path in folder.glob("*.[eE][mM][lL]"):
        raw = path.read_bytes()
        mail = BytesParser(policy=policy.default).parsebytes(raw)
        if parseaddr(str(mail.get("From", "")))[1].lower() not in OUTGOING:
            continue
        for part in mail.walk():
            if part.is_multipart():
                continue
            digest = sha256(part.get_payload(decode=True) or b"").hexdigest()
            if digest in matches:
                matches[digest].add(ingest(raw))
    return matches


@transaction.atomic
def store(path, digest, matches, *, require_number=False, attachment=None, parsed=None):

    doc = Document.objects.filter(digest=digest).first()
    if not doc:
        data = attachment if attachment is not None else path.read_bytes()
        fields, items, ocr = parsed or parse(data)
        if attachment is not None and not all(
            fields.get(key) for key in ("number", "issued", "total", "buyer_inn")
        ):
            return
        if require_number and not fields["number"]:
            raise ValueError("Не распознан номер счёта")
        invoice = Invoice.objects.create(**fields)
        for item in items:
            item.invoice = invoice
        invoice.invoiceitem_set.bulk_create(items)
        doc = Document.objects.create(
            invoice=invoice,
            filename=path.name,
            kind="invoice",
            pdf=ContentFile(data, name=digest + ".pdf"),
            version=1,
            digest=digest,
            ocr=ocr,
        )
    if doc.source_id:
        matches.add(doc.source)
    for message in matches:
        Candidate.objects.get_or_create(document=doc, message=message)
    if doc.chosen:
        return
    sources = (
        Message.objects.filter(candidate__document=doc)
        .order_by("thread_id", "pk")
        .distinct("thread_id")
    )
    if not sources:
        return
    source = sources[0] if len(sources) == 1 else None
    if doc.source != source or (
        source and not doc.invoice.client_id and source.thread.client_id
    ):
        doc.source = source
        doc.save(update_fields=["source"])
        from core.business import bind

        bind(doc.invoice, source.thread if source else None, source)


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--folder", default="samples/invoices")
        parser.add_argument("--mail", default="samples/mail")

    def handle(self, folder, mail, **options):
        files = {
            sha256(p.read_bytes()).hexdigest(): p
            for p in Path(folder).glob("*.[pP][dD][fF]")
        }
        if not files:
            raise CommandError("Нет PDF")
        matches = sources(Path(mail), files)
        for digest, path in files.items():
            store(path, digest, matches[digest])
        self.stdout.write(
            f"PDF: {len(files)}. Однозначных совпадений: {sum(len(m) == 1 for m in matches.values())}"
        )
