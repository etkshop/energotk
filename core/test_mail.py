import re
from pathlib import Path

import pytest
from django.core.management import call_command

from .mail import ingest
from .models import Delivery, Message, Thread, User

pytestmark = pytest.mark.django_db
samples = list(Path("samples/mail").glob("*.eml"))


def test_directory(client):
    call_command("import_eml")
    count = Message.objects.count()
    assert count == len(samples) > Thread.objects.count() > 0
    call_command("import_eml")
    assert Message.objects.count() == count
    call_command("seed")
    for user in User.objects.all():
        client.force_login(user)
        page = client.get("/")
        assert page.content.count(b"data-thread=") == Thread.objects.count()
        assert sum(t.size for t in page.context["threads"]) == count


def test_missing_id_and_delivery():
    raw = re.sub(rb"(?im)^message-id:.*\n", b"", samples[0].read_bytes())
    msg = ingest(raw)
    assert not msg.message_id
    for box in ("first", "second", "first"):
        copy = b"Delivered-To: " + box.encode() + b"@example.org\r\n" + raw
        assert ingest(copy, (box, "INBOX", 1, 7)) == msg
    assert Delivery.objects.count() == 2
    assert Message.objects.count() == 1
    other = b"Subject: Other\n\nOther"
    assert ingest(other, ("first", "INBOX", 1, 7)).conflict
    assert Message.objects.filter(conflict=True).count() == 2
    assert ingest(other, ("first", "INBOX", 2, 7)) != msg


def test_reverse_and_bridge():
    ingest(b"Message-ID: <c@x>\nIn-Reply-To: <b@x>\n\nc")
    ingest(b"Message-ID: <a@x>\n\na")
    assert Thread.objects.count() == 2
    ingest(b"Message-ID: <b@x>\nReferences: <a@x>\n\nb")
    assert Thread.objects.count() == 1
    assert Message.objects.count() == 3
    raw = b"Message-ID: <a@x>\n\nchanged"
    assert ingest(raw).conflict and ingest(raw).conflict
    assert Message.objects.count() == 4 and Thread.objects.count() == 2


def test_html_and_shared_parent(client):
    msg = ingest(
        b"Message-ID: <a@x>\nReferences: <missing@x>\nContent-Type: text/html\n\n"
        b"<p>Hello</p><img src='https://example.org/x'><script>alert(1)</script>"
    )
    ingest(b"Message-ID: <b@x>\nIn-Reply-To: <missing@x>\n\nSecond")
    url = f"/thread/{msg.thread_id}/"
    assert client.get(url).status_code == 302
    client.force_login(User.objects.create_user("test"))
    page = client.get(url).content
    assert page.count(b"<article>") == 2
    assert b"Hello" in page and b"Second" in page
    assert b"example.org/x" not in page and b"alert(1)" not in page


def test_confirm(client):
    from .models import Client, MergeRequest

    a = ingest(b"Message-ID: <a@x>\n\na")
    a.thread.client = Client.objects.create(name="A")
    a.thread.save()
    ingest(b"Message-ID: <b@x>\n\nb")
    ingest(b"Message-ID: <c@x>\nReferences: <a@x> <b@x>\n\nc")
    assert Thread.objects.count() == 2
    req = MergeRequest.objects.get()
    client.force_login(User.objects.create_user("test"))
    assert client.post(f"/merge/{req.pk}/", {"keep": a.thread_id}).status_code == 302
    assert Thread.objects.get().client.name == "A"
