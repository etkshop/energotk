from email.message import EmailMessage
from pathlib import Path

import pymupdf
import pytest
from django.core.management import call_command

from .invoices import parse
from .models import Document, Invoice, User

pytestmark = pytest.mark.django_db
files = sorted(Path("samples/invoices").glob("*УТ-1049[01] от 01.12.2026*.pdf"))


def test_forms():
    assert len(files) == 4
    for f in files:
        fields, items, ocr = parse(f.read_bytes())
        assert not ocr and fields["number"] in f.name
        assert fields["issued"].isoformat() == "2026-12-01"
        assert fields["buyer"] and len(fields["buyer_inn"]) in (10, 12)
        assert fields["vat"] > 0 and fields["total"] == sum(
            i.quantity * i.price for i in items
        )
        if "10490" in f.name:
            assert fields["total"] == 87000 and len(items) == 1


def test_scan():
    with pymupdf.open(files[0]) as src, pymupdf.open() as scan:
        page = scan.new_page()
        assert parse(scan.tobytes())[0]["number"] == ""
        page.insert_image(
            page.rect, pixmap=src[0].get_pixmap(matrix=pymupdf.Matrix(3, 3))
        )
        fields, _, ocr = parse(scan.tobytes())
        assert ocr and fields["number"] == "УТ-10490"


def test_attachment_and_reissue(tmp_path, settings, client):
    settings.MEDIA_ROOT = tmp_path / "store"
    msg = EmailMessage()
    msg["From"] = "sales@energotk.ru"
    msg["Message-ID"] = "<invoice@example.test>"
    msg.add_attachment(
        files[0].read_bytes(),
        maintype="application",
        subtype="pdf",
        filename="copy.pdf",
    )
    (tmp_path / "out.eml").write_bytes(msg.as_bytes())
    for _ in range(2):
        call_command("import_invoices", mail=str(tmp_path))
    assert Document.objects.count() == len(list(Path("samples/invoices").glob("*.pdf")))
    doc = Document.objects.get(filename=files[0].name)
    assert doc.invoice.thread_id == doc.source.thread_id
    previous = Invoice.objects.exclude(pk=doc.invoice_id).get(number=doc.invoice.number)
    assert doc.invoice.replaces_id is None
    url = f"/invoices/{doc.invoice_id}/"
    assert client.get(url).status_code == 302
    client.force_login(User.objects.create_user("test"))
    page = client.get(url)
    assert files[0].name in page.content.decode()
    data = {
        "replaces": previous.pk,
        "number": doc.invoice.number,
        "buyer": "Тест",
        "total": "87000",
        "issued": "2026-12-01",
        "vat": "15688.52",
    }
    items = page.context["items"]
    data.update(
        {f"{items.prefix}-{k}": v for k, v in items.management_form.initial.items()}
    )
    for row in items.initial_forms:
        data.update({f"{row.prefix}-{k}": v for k, v in row.initial.items()})
        data[row.prefix + "-id"] = row.instance.pk
        data[row.prefix + "-name"] = "Тестовая позиция"
    assert client.post(url, data).status_code == 302
    bill = Invoice.objects.get(pk=doc.invoice_id)
    assert bill.replaces == previous and bill.buyer == "Тест"
    assert bill.invoiceitem_set.get().name == "Тестовая позиция"
    call_command("import_invoices", mail=str(tmp_path))
    bill.refresh_from_db()
    assert bill.buyer == "Тест" and bill.replaces == previous
