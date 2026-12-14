from datetime import timedelta

import pytest
from django.utils import timezone

from .mail import ingest
from .models import Allocation, Document, Invoice, Payment, Reminder, User

pytestmark = pytest.mark.django_db


@pytest.fixture
def mail(client):
    client.force_login(User.objects.create_user("test"))
    return ingest(b"From: a@example.test\nMessage-ID: <a@test>\n\nHello")


def legacy_counts(client):
    from .models import Thread
    from .queues import dashboard

    return dashboard(
        User.objects.get(pk=client.session["_auth_user_id"]),
        Thread.objects.all(),
        "all",
    )["counts"]


def test_transition(client, mail):
    def counts():
        return legacy_counts(client)

    mail.sent_at = timezone.now() - timedelta(days=5)
    mail.save()
    assert counts()["new"] == 1
    bill = Invoice.objects.create(
        thread=mail.thread,
        number="A",
        total=100,
        issued=timezone.localdate() - timedelta(days=2),
    )
    assert counts()["new"] == 0 and counts()["late"] == 1
    client.post("/queues/", {"days": 4})
    assert counts()["late"] == 0
    Allocation.objects.create(
        invoice=bill,
        payment=Payment.objects.create(amount=100, bank_key="a"),
        amount=100,
        reason="test",
    )
    assert counts()["carrier"] == counts()["upd"] == 1
    client.post("/queues/", {"thread": mail.thread_id, "flag": "carrier"})
    assert not counts()["carrier"]
    client.post("/queues/", {"ship": bill.pk})
    assert counts()["upd"] == 1
    assert client.get("/digest/").context["groups"]["Отгружено без УПД"] == [bill]
    Document.objects.create(invoice=bill, kind="upd", version=1, digest="test")
    assert not counts()["upd"]


def test_reply_and_reminder(client, mail):
    due = timezone.now() - timedelta(minutes=1)
    client.post("/queues/", {"message": mail.pk, "due": due.isoformat()})
    assert Reminder.objects.get().message == mail
    for flag in ("waiting", "done"):
        client.post("/queues/", {"thread": mail.thread_id, "flag": flag})
    counts = legacy_counts(client)
    assert counts["all"] == counts["inbox"] == counts["reminders"] == 1
    assert not counts["new"] and not counts["waiting"]
    reply = (
        b"From: a@example.test\nMessage-ID: <b@test>\nIn-Reply-To: <a@test>\n\nReply"
    )
    ingest(reply)
    assert legacy_counts(client)["new"] == 1 and not legacy_counts(client)["waiting"]
    assert Reminder.objects.get().message == mail
    assert client.get("/alerts/").json()[0]["message"] == mail.pk
    client.post("/queues/", {"thread": mail.thread_id, "flag": "done"})
    ingest(reply)
    assert not legacy_counts(client)["new"]
    client.force_login(User.objects.create_user("other"))
    assert not client.get("/alerts/").json()
    assert legacy_counts(client)["new"] == 1


def test_digest_and_queues_are_distinct(client, mail):

    bill = Invoice.objects.create(
        thread=mail.thread, number="A", total=200, shipment_confirmed_at=timezone.now()
    )
    Allocation.objects.create(
        invoice=bill,
        payment=Payment.objects.create(amount=50, bank_key="partial"),
        amount=50,
        reason="test",
    )
    counts = legacy_counts(client)
    assert counts["carrier"] == 0 and counts["upd"] == 0
    Document.objects.create(invoice=bill, kind="upd", version=1, digest="test")
    assert not client.get("/digest/").context["groups"]["Отгружено без УПД"]
    client.post("/queues/", {"thread": mail.thread_id, "flag": "done"})
    ingest(b"From: sales@energotk.ru\nIn-Reply-To: <a@test>\n\nSent")
    assert legacy_counts(client)["carrier"] == 0
