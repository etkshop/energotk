import json
from unittest.mock import patch

import pytest
from django.core.management import call_command

from .models import Delivery, Job, MailboxSettings, Message, User
from .outbox.models import Draft

pytestmark = pytest.mark.django_db


@pytest.fixture
def login(client):
    client.force_login(User.objects.create_user("test"))
    return client


def details(protocol):
    return dict(
        host=protocol + ".example.test",
        port=993 if protocol == "imap" else 465,
        login="sales@example.test",
        password="test_secret",
        ssl="on",
    )


@pytest.mark.parametrize("protocol", ["smtp", "imap"])
def test_settings(login, protocol):
    url = f"/settings/mail/0/{protocol}/"
    data = details(protocol)
    assert login.post(url, data).status_code == 302
    config = MailboxSettings.objects.get()
    assert (
        config.encrypted_password and data["password"] not in config.encrypted_password
    )
    assert data["password"] not in json.dumps(list(Job.objects.values()))
    html = login.get("/settings/").content.decode()
    assert data["password"] not in html and "••••••••" in html
    data["password"] = ""
    with (
        patch("core.mailboxes.check_host"),
        patch(
            "core.mailboxes.imaplib.IMAP4_SSL"
            if protocol == "imap"
            else "core.mailboxes.smtplib.SMTP_SSL"
        ) as server,
    ):
        server.return_value.list.return_value = ("OK", [b'() "/" INBOX'])
        assert login.post(url, dict(data, check=1)).json()["ok"]
        server.return_value.login.assert_called_once_with(data["login"], "test_secret")
        server.return_value.sendmail.assert_not_called()
    data["host"] = "changed.example.test"
    assert not login.post(url, dict(data, check=1)).json()["ok"]


def test_sync(login):
    login.post("/settings/mail/0/imap/", details("imap"))
    with (
        patch("core.mailboxes.check_host"),
        patch("core.mailboxes.imaplib.IMAP4_SSL") as server,
    ):
        conn = server.return_value
        conn.list.return_value = ("OK", [b'(\\Sent) "/" "Sent"'])
        conn.select.return_value = ("OK", [b"1"])
        conn.response.return_value = ("UIDVALIDITY", [b"2"])
        conn.uid.side_effect = lambda op, *args: (
            "OK",
            [b"8"]
            if op == "SEARCH"
            else [(b"8", b"From: a@example.test\nMessage-ID: <a@test>\n\nHi")],
        )
        call_command("worker", once=True)
        assert conn.select.call_count == 2 and all(
            c.kwargs["readonly"] for c in conn.select.call_args_list
        )
        assert Message.objects.count() == 1 and Delivery.objects.count() == 2
        assert MailboxSettings.objects.get().last_sync
        assert Job.objects.get().status == "done"


def test_compose(login):
    from .mail import ingest

    msg = ingest(b"From: a@example.test\nSubject: Hello\n\nHello")
    url = login.post("/drafts/", {"thread": msg.thread_id}).url
    assert Draft.objects.get().reply == msg
    page = login.get(url)
    assert page.context["form"].initial["thread"] == msg.thread_id
    assert (
        login.post(url, dict(action="save", revision=0, thread="")).status_code == 200
    )
    assert Draft.objects.get().reply is None


def test_errors_are_safe(login):
    from imaplib import IMAP4

    url = "/settings/mail/1/imap/"
    data = details("imap")
    with (
        patch("core.mailboxes.check_host"),
        patch("core.mailboxes.imaplib.IMAP4_SSL") as server,
    ):
        server.return_value.login.side_effect = IMAP4.error(data["password"])
        result = login.post(url, dict(data, check=1)).json()
        assert not result["ok"] and not MailboxSettings.objects.exists()
        assert login.post(url, data).status_code == 302
        call_command("worker", once=True)
    obj = MailboxSettings.objects.get()
    assert obj.mailbox == "etk2001@mail.ru"
    assert data["password"] not in obj.status and "пароль" in obj.status
    assert not login.get(url).json()["ok"]
    assert Job.objects.get().status == "failed"


def test_starttls(login):
    data = details("smtp")
    del data["ssl"]
    with (
        patch("core.mailboxes.check_host"),
        patch("core.mailboxes.smtplib.SMTP") as server,
    ):
        result = login.post("/settings/mail/1/smtp/", dict(data, check=1)).json()
        assert result["ok"]
        server.return_value.starttls.assert_called_once()
        server.return_value.sendmail.assert_not_called()
