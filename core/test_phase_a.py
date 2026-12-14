from email.message import EmailMessage
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from .mail import ingest
from .models import MailboxSettings, Message, Snippet, User
from .outbox.models import Draft
from .outbox.worker import deliver_one

pytestmark = pytest.mark.django_db


@pytest.fixture
def letter(client):
    client.force_login(User.objects.create_user("test"))
    msg = EmailMessage()
    msg["From"] = "a@example.test"
    msg["To"] = "sales@energotk.ru, b@example.test"
    msg["Cc"] = "c@example.test"
    msg["Message-ID"] = "<start@test>"
    msg["Subject"] = "Hello"
    msg["Date"] = "Mon, 14 Dec 2026 10:00:00 +0000"
    msg.set_content("Original")
    msg.add_attachment(
        b"%PDF-1.4", maintype="application", subtype="pdf", filename="doc.pdf"
    )
    return ingest(msg.as_bytes())


@pytest.mark.parametrize("mode", ["reply", "all", "forward"])
def test_actions(client, letter, mode):
    client.post("/mail/settings/", {"signature": "Regards"})
    client.post("/mail/settings/", {"title": "Test", "text": "Snippet"})
    url = client.post("/drafts/", {"reply": letter.pk, "mode": mode}).url
    draft = Draft.objects.get()
    assert "Regards" in draft.body and "Original" in draft.body
    assert (
        draft.recipient
        == {
            "reply": "a@example.test",
            "all": "a@example.test, b@example.test, c@example.test",
            "forward": "",
        }[mode]
    )
    assert b"Snippet" in client.get(url).content
    assert draft.upload_set.exists() == (mode == "forward")
    snippet = Snippet.objects.get()
    client.post("/mail/settings/", dict(id=snippet.pk, title="New", text="Edited"))
    assert Snippet.objects.get().text == "Edited"
    client.post("/mail/settings/", dict(id=snippet.pk, delete=1))
    assert not Snippet.objects.exists()


def test_flags(client, letter):
    for action in ("star", "read", "archive"):
        client.post(f"/mail/{letter.pk}/flag/", {"action": action})
    assert not client.get("/").context["rows"]
    row = client.get("/?q=all").context["rows"][0]
    assert row.star and not row.unread
    assert not client.get("/?q=sent").context["rows"]
    assert (
        client.get(f"/part/{letter.part_set.get().pk}/?preview=1")["Content-Type"]
        == "application/pdf"
    )


def test_search_thread(client, letter):
    ingest(b"In-Reply-To: <start@test>\nSubject: Next\n\nSecond")
    assert len(client.get("/").context["rows"]) == 2
    for term in [
        "Original",
        "от:a@example.test",
        "кому:c@example.test",
        "тема:Hello",
        "дата:2026-12-14",
    ]:
        assert [x.pk for x in client.get("/", {"s": term}).context["rows"]] == [
            letter.pk
        ]
    assert len(client.get(f"/thread/{letter.thread_id}/").context["messages"]) == 2
    assert len(client.get(f"/mail/{letter.pk}/").context["messages"]) == 1


def test_send(client, letter, settings, tmp_path):
    settings.EMAIL_FILE_PATH = tmp_path
    MailboxSettings.objects.create(
        protocol="smtp",
        port=465,
        mailbox="sales@energotk.ru",
        encrypted_password="mock",
    )
    url = client.post("/drafts/").url
    assert (
        client.post(
            url,
            dict(
                action="send",
                sender="sales@energotk.ru",
                revision=0,
                recipient="x@test.ru, y@test.ru",
                subject="Sent",
                body="<b>Hello</b>",
                files=SimpleUploadedFile("file.txt", b"data"),
            ),
        ).status_code
        == 200
    )
    Draft.objects.update(due=timezone.now())
    with patch("core.outbox.worker.connection") as server:
        smtp = server.return_value.__enter__.return_value
        smtp.sendmail.return_value = {}
        assert deliver_one()
        assert smtp.sendmail.call_args.args[1] == ["x@test.ru", "y@test.ru"]
        assert b"file.txt" in smtp.sendmail.call_args.args[2]
    assert not client.get("/drafts/").context["items"]
    assert client.get("/?q=sent").context["rows"][0].subject == "Sent"
    assert bytes(Message.objects.get(is_outgoing=True).part_set.get().data) == b"data"


def test_personal_and_restore(client, letter):
    url = f"/mail/{letter.pk}/flag/"
    for action in ("trash", "spam"):
        client.post(url, {"action": action})
        assert not client.get("/").context["rows"]
        assert client.get("/?q=" + action).context["rows"][0] == letter
        client.post(url, {"action": "restore"})
    client.post(url, {"action": "star"})
    client.force_login(User.objects.create_user("other"))
    assert not client.get("/").context["rows"][0].star


def test_limit(client, letter):
    url = client.post("/drafts/").url
    response = client.post(
        url,
        dict(
            action="save",
            revision=0,
            files=SimpleUploadedFile("large", b"x" * (10 * 1024 * 1024 + 1)),
        ),
    )
    assert response.status_code == 400 and not Draft.objects.get().upload_set.exists()


def test_file_not_sent(client, letter, settings, tmp_path):
    settings.EMAIL_FILE_PATH = tmp_path
    url = client.post("/drafts/").url
    client.post(
        url,
        dict(
            action="send", revision=0, recipient="x@test.ru", subject="local", body="hi"
        ),
    )
    Draft.objects.update(due=timezone.now())
    assert deliver_one()
    assert not client.get("/?q=sent").context["rows"]


def test_priority_and_search(client, letter):
    other = ingest(b"Subject: Older\n\nAnother")
    client.post(f"/mail/{other.pk}/flag/", {"action": "star"})
    assert client.get("/").context["rows"][0] == other
    client.get(f"/mail/{letter.pk}/")
    assert not client.get("/", {"s": "Hello"}).context["rows"][0].unread
    client.post(f"/mail/{letter.pk}/flag/", {"action": "unread"})
    assert client.get("/", {"s": "Hello"}).context["rows"][0].unread
    assert not client.get("/", {"s": "дата:invalid"}).context["rows"]


def test_rehydrate(letter):
    raw = b"From: author@example.test\nTo: other@example.test\n\nContent"
    msg = ingest(raw)
    Message.objects.filter(pk=msg.pk).update(mime_loaded=False, recipients="")
    restored = ingest(raw)
    assert restored.pk == msg.pk and restored.recipients == "other@example.test"
