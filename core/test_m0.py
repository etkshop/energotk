import os
from hashlib import sha256
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction

from . import models as m

pytestmark = pytest.mark.django_db


def test_access(client):
    assert client.get("/").status_code == 302
    call_command("seed")
    call_command("seed")
    assert m.User.objects.count() == 3
    for name in ("manager1", "manager2", "lead"):
        auth = dict(username=name, password="wrong")
        assert client.post("/login/", auth).status_code == 200
        auth["password"] = os.environ[name.upper() + "_PASSWORD"]
        assert client.post("/login/", auth).status_code == 302
        page = client.get("/").content.decode()
        assert 'class="peek"' not in page and 'Входящие' in page
        assert "Менеджер" in page and "Руководитель" not in page
        client.post("/logout/")
        assert client.get("/").status_code == 302


def test_source_and_audit():
    thread = m.Thread.objects.create()
    sample = next(Path("samples/mail").glob("*.eml"))
    fields = dict(thread=thread, digest=sha256(sample.read_bytes()).hexdigest())
    mail = m.Message.objects.create(**fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        m.Message.objects.create(**fields)
    m.Message.objects.update(subject="Изменено")
    mail.delete()
    assert list(
        m.Action.objects.filter(entity="core_message")
        .order_by("id")
        .values_list("operation", flat=True)
    ) == ["INSERT", "UPDATE", "DELETE"]


def test_partial_payment():
    payment = m.Payment.objects.create(bank_key="x", amount=70)
    for num, part in [("1", 50), ("2", 20)]:
        invoice = m.Invoice.objects.create(number=num, total=100)
        m.Allocation.objects.create(
            payment=payment, invoice=invoice, amount=part, reason="manual"
        )
    assert sum(a.amount for a in payment.allocation_set.all()) == 70


def test_worker():
    m.Job.objects.create(kind="unknown")
    m.Job.objects.create(kind="ping")
    for _ in range(3):
        call_command("worker", once=True)
    assert list(m.Job.objects.order_by("id").values_list("status", flat=True)) == [
        "failed",
        "done",
    ]


def test_actor(rf):
    from django.http import HttpResponse

    from .audit import actor

    request = rf.get("/")
    request.user = m.User.objects.create_user("test")
    actor(lambda req: HttpResponse(m.Thread.objects.create().pk))(request)
    assert m.Action.objects.get(entity="core_thread").actor == request.user


@pytest.mark.django_db(transaction=True)
def test_migration_roundtrip():
    call_command("migrate", "core", "zero", interactive=False)
    call_command("migrate", interactive=False)
    m.Thread.objects.create()
    assert m.Action.objects.filter(entity="core_thread").exists()
