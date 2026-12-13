from datetime import date
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command

from .mailboxes import synchronize
from .models import Action, Client, MailboxSettings, Message, Thread, User
from .test_mailboxes import details

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(client):
    client.force_login(User.objects.create_user("test"))
    return client


def test_discovery(manager):
    url = "/settings/mail/0/imap/"
    with patch("core.mailboxes.connection") as conn:
        conn.return_value.__enter__.return_value.list.return_value = (
            "OK",
            [
                b'() "/" INBOX',
                rb'(\Sent) "/" "&BB4EQgQ,BEAEMAQyBDsENQQ9BD0ESwQ1-"',
                b'() "/" Archive',
            ],
        )
        result = manager.post(url, dict(details("imap"), check=1)).json()
    obj = MailboxSettings.objects.get()
    assert (
        obj.available_folders
        == result["folders"]
        == ["INBOX", "Отправленные", "Archive"]
    )
    assert not obj.encrypted_password
    manager.post(
        url,
        dict(
            details("imap"), sync_from_date="", sync_folders=["Отправленные", "Archive"]
        ),
    )
    obj.refresh_from_db()
    assert obj.sync_from_date is None and obj.sync_folders == [
        "Отправленные",
        "Archive",
    ]
    manager.post(
        url, dict(details("imap"), password="", sync_from_date="2026-12-01", resync=1)
    )
    obj.refresh_from_db()
    assert obj.sync_from_date == date(2026, 12, 1) and obj.revision == 2


@pytest.mark.parametrize("cutoff", [date(2026, 12, 1), None])
def test_sync_folders(manager, cutoff):
    obj = MailboxSettings.objects.create(
        mailbox="a@example.test",
        protocol="imap",
        port=993,
        sync_from_date=cutoff,
        sync_folders=["Archive", "Sent"],
    )
    conn = MagicMock()
    conn.select.return_value = ("OK", [b"2"])
    conn.response.return_value = ("OK", [b"4"])

    def uid(cmd, *args):
        if cmd == "SEARCH":
            return "OK", [b"2" if args[-2:] == ("SINCE", "01-Dec-2026") else b"1 2"]
        subject = conn.select.call_args.args[0].strip('"') + args[0].decode()
        return "OK", [(b"1", f"Subject: {subject}\n\n{subject}".encode())]

    conn.uid.side_effect = uid
    with patch("core.mailboxes.connection") as connect:
        connect.return_value.__enter__.return_value = conn
        synchronize(obj)
    assert conn.select.call_count == 2
    assert Message.objects.count() == (2 if cutoff else 4)
    assert Message.objects.get(subject="Sent2").is_outgoing
    assert manager.get("/").context["counts"]["new"] == (1 if cutoff else 2)
    page = manager.get("/?folder=Sent&q=all")
    assert page.context["folders"]["Sent"] == (1 if cutoff else 2)
    assert b"Sent2" in page.content and b"Archive2" not in page.content


def test_clear(manager):
    MailboxSettings.objects.create(protocol="imap", port=993)
    from django.utils import timezone

    from .models import Allocation, Invoice, Payment, Reminder

    msg = Message.objects.create(
        thread=Thread.objects.create(client=Client.objects.create(name="Test"))
    )
    invoice = Invoice.objects.create(thread=msg.thread)
    payment = Payment.objects.create(amount=10)
    Allocation.objects.create(invoice=invoice, payment=payment, amount=10)
    Reminder.objects.create(message=msg, user=User.objects.get(), due=timezone.now())
    output = StringIO()
    call_command("clear_mail_data", "--keep-users", "--dry-run", stdout=output)
    assert "Message" in output.getvalue() and Message.objects.exists()
    call_command("clear_mail_data", "--keep-users")
    assert not any(
        m.objects.exists()
        for m in (
            Thread,
            Message,
            Client,
            Action,
            Invoice,
            Payment,
            Reminder,
            Allocation,
        )
    )
    assert User.objects.exists() and MailboxSettings.objects.exists()
