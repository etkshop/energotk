from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from .mail import ingest
from .models import Client, Contact, Invoice, Payment, User
from .outbox.models import Draft
from .outbox.worker import deliver_one

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def manager(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.EMAIL_FILE_PATH = tmp_path / "testmail"
    client.force_login(User.objects.create_user("test"))


def test_domain(client):
    a = ingest(b"From: Anna <a@company.test>\n\nOne")
    ingest(b"From: b@company.test\n\nTwo")
    assert Client.objects.get().contacts.count() == 2
    assert Contact.objects.get(email="a@company.test").name == "Anna"
    assert 'id="contact-panel"' in client.get(f"/mail/{a.pk}/").content.decode()
    m = ingest(b"Subject: Info\n\nNone")
    assert 'id="contact-panel"' not in client.get(f"/mail/{m.pk}/").content.decode()


@pytest.mark.parametrize("data", [None, b"invalid pdf"])
def test_no_invoice(client, data):
    msg = EmailMessage()
    msg["Subject"] = "Счёт №1234"
    if data:
        msg.add_attachment(
            data, maintype="application", subtype="pdf", filename="file.pdf"
        )
    item = ingest(msg.as_bytes(), outgoing=True)
    assert not Invoice.objects.exists()
    assert b"data-invoice" not in client.get(f"/mail/{item.pk}/").content


def test_cycle(client):
    incoming = ingest(b"From: a@company.test\nMessage-ID: <a@test>\n\nHi")
    url = client.post("/drafts/", {"reply": incoming.pk}).url
    pdf = next(Path("samples/invoices").glob("*УТ-10490 от 01.12.2026*.pdf"))
    assert (
        client.post(
            url,
            dict(
                action="send",
                revision=0,
                recipient="a@company.test",
                subject="Test",
                body="ТК: Деловые Линии",
                files=SimpleUploadedFile(pdf.name, pdf.read_bytes()),
            ),
        ).status_code
        == 200
    )
    Draft.objects.update(due=timezone.now())
    assert deliver_one()
    bill = Invoice.objects.get()
    assert bill.thread_id == incoming.thread_id and bill.client == Client.objects.get()
    url = f"/thread/{bill.thread_id}/"
    html = client.get(url).content.decode()
    assert (
        "data-invoice" in html and "ТК: Деловые Линии" in html and "Оплачен" not in html
    )
    assert not client.get("/unpaid/").context["late"]
    bill.thread.message_set.update(sent_at=timezone.now() - timedelta(days=4))
    bill.issued = timezone.localdate() - timedelta(days=5)
    bill.save()
    assert list(client.get("/unpaid/").context["late"]) == [bill]
    assert client.post(f"/remind/{bill.pk}/").status_code == 302
    assert bill.number in Draft.objects.get(status="draft").body
    sample = (
        Path("statements/samples/example.mxl")
        .read_text()
        .replace("ЭТ-101", bill.number)
    )
    client.post(
        "/statements/", {"statement": SimpleUploadedFile("test.mxl", sample.encode())}
    )
    payment = Payment.objects.get(amount="1200.50")
    assert (
        bill
        in next(
            p
            for p in client.get("/statements/").context["payments"]
            if p.pk == payment.pk
        ).candidates
    )
    assert (
        client.post(
            "/statements/",
            dict(
                action="confirm",
                payment=payment.pk,
                invoice=bill.pk,
                remaining="1200.50",
                amount="1200.50",
            ),
        ).status_code
        == 302
    )
    assert not client.get("/unpaid/").context["late"]
    assert "Частично" in client.get(url).content.decode()
    assert "85799" in client.get(f"/invoices/{bill.pk}/").content.decode().replace(
        "\xa0", ""
    ).replace(" ", "")
    bill.allocation_set.create(
        payment=Payment.objects.create(amount="85799.50", bank_key="rest"),
        amount="85799.50",
    )
    assert "Оплачен" in client.get(url).content.decode()


def test_public_domains_and_carriers(client):
    ingest(b"From: a@gmail.com\n\nOne")
    ingest(b"From: b@gmail.com\n\nTwo")
    carrier = ingest(b"From: info@dellin.ru\n\nThree")
    assert Client.objects.count() == 2
    html = client.get(f"/mail/{carrier.pk}/").content.decode()
    assert "ТК: Деловые Линии" in html and 'id="contact-panel"' not in html


def test_silence(client):
    old = ingest(b"From: buyer@north.test\nMessage-ID: <quiet@test>\n\nHello")
    old.sent_at = timezone.now() - timedelta(days=10)
    old.save()
    bill = Invoice.objects.create(
        thread=old.thread, number="42", issued=old.sent_at.date(), total=100
    )
    assert list(client.get("/unpaid/").context["late"]) == [bill]
    assert b"data-invoice" not in client.get(f"/mail/{old.pk}/").content
    ingest(b"From: buyer@north.test\nIn-Reply-To: <quiet@test>\n\nNew reply")
    assert not client.get("/unpaid/").context["late"]
    assert client.post(f"/remind/{bill.pk}/").status_code == 404


def test_settings(client):
    from .models import Preferences, RegionAssignment

    page = client.get("/settings/")
    assert "Импорт выписки" in page.content.decode()
    data = dict(
        page.context["business_form"].initial,
        days=7,
        domains="carrier.test",
        business=1,
        csv=SimpleUploadedFile("codes.csv", b"SKU1\nSKU2"),
        **{f"user{User.objects.get().pk}": "Москва"},
    )
    assert client.post("/legacy/settings/", data).status_code == 302
    assert RegionAssignment.objects.get().region == "Москва"
    assert Preferences.objects.get().data["skus"] == "SKU1\nSKU2"
    assert client.get("/unpaid/").context["days"] == 7


@pytest.mark.parametrize("create", [False, True])
def test_domain_conflict(client, create):
    original = Client.objects.create(
        name="First", domain="company.test", inn="1234567890"
    )
    raw = (
        "From: user@company.test\nMessage-ID: <conflict@company.test>\n\nИНН: 123456789012"
    ).encode()
    msg = ingest(raw)
    assert not msg.thread.client_id and not Contact.objects.exists()
    assert (
        "Возможно, письмо от другой организации"
        in client.get(f"/mail/{msg.pk}/").content.decode()
    )
    data = dict(name="Other", inn="123456789012")
    if not create:
        data = {"customer": Client.objects.create(**data).pk}
    assert client.post(f"/mail/{msg.pk}/company/", data).status_code == 302
    msg = ingest(raw)
    assert msg.manual_client.name == "Other" and not msg.review_inns
    assert Client.objects.get(domain="company.test") == original
    assert (
        ingest(b"From: another@company.test\n\nHello").thread.client_id == original.pk
    )


def test_conflict_reply(client):
    original = Client.objects.create(
        name="First", domain="company.test", inn="1234567890"
    )
    parent = ingest(b"Message-ID: <first@test>\nFrom: a@company.test\n\nHi")
    msg = ingest(
        "In-Reply-To: <first@test>\nFrom: a@company.test\n\nИНН 0000000001".encode()
    )
    assert msg.review_inns
    assert client.get(f"/mail/{msg.pk}/").context["customer"] is None
    client.post(f"/mail/{msg.pk}/company/", dict(name="Second", inn="0000000001"))
    parent.refresh_from_db()
    assert parent.thread.client == original
    assert client.get(f"/mail/{parent.pk}/").context["history"]["count"] == 1


def test_pdf_mismatch(client):
    Client.objects.create(name="First", domain="company.test", inn="0000000000")
    pdf = next(Path("samples/invoices").glob("*УТ-10490 от 01.12.2026*.pdf"))
    email = EmailMessage()
    email["To"] = "b@company.test"
    email.add_attachment(
        pdf.read_bytes(), maintype="application", subtype="pdf", filename="test.pdf"
    )
    msg = ingest(email.as_bytes(), outgoing=True)
    bill = Invoice.objects.get()
    assert msg.review_inns == [bill.buyer_inn] and not bill.client_id
    client.post(f"/mail/{msg.pk}/company/", dict(name="Second", inn=bill.buyer_inn))
    bill.refresh_from_db()
    assert bill.client.name == "Second"


def test_same_inn():
    company = Client.objects.create(
        name="First", domain="company.test", inn="1234567890"
    )
    msg = ingest(
        "From: a@company.test\nContent-Type: text/plain; charset=utf-8\n\nИНН 1234567890".encode()
    )
    assert msg.thread.client == company and not msg.review_inns
