from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import connections
from django.test import Client
from django.utils import timezone

from core.models import User

from .models import Draft
from .worker import deliver_one

pytestmark = pytest.mark.django_db
data = dict(
    revision=0,
    recipient="to@example.test",
    subject="Test",
    body="**hello**",
    action="send",
)


@pytest.fixture
def url(client, settings, tmp_path):
    settings.EMAIL_FILE_PATH = str(tmp_path)
    client.force_login(User.objects.create_user("first"))
    return client.post("/drafts/").url


def expire():
    Draft.objects.update(due=timezone.now() - timedelta(seconds=1))


def test_file(client, url, tmp_path):
    assert client.post(url, data).json()["seconds"] == 7
    assert not deliver_one()
    expire()
    assert client.post(url, dict(action="cancel", revision=1)).status_code == 409
    assert deliver_one() and not deliver_one()
    (file,) = tmp_path.iterdir()
    assert "To: to@example.test" in file.read_text()
    assert Draft.objects.get().status == "sent"


def test_cancel(client, url):
    client.post(url, data)
    assert (
        client.post(url, dict(action="cancel", revision=1)).json()["status"] == "draft"
    )
    expire()
    assert not deliver_one()
    assert data["body"] in client.get(url).content.decode()


def test_autosave(client, url):
    partial = dict(data, action="save", recipient="unfinished")
    assert client.post(url, partial).json()["revision"] == 1
    assert client.post(url, data).status_code == 409
    assert "unfinished" in client.get(url).content.decode()
    assert client.post(url, dict(data, revision=1, recipient="bad")).status_code == 400


@pytest.mark.django_db(transaction=True)
def test_race(client, url, tmp_path):
    other = Client()
    other.force_login(User.objects.create_user("second"))
    barrier = Barrier(2)

    def send(browser):
        try:
            barrier.wait()
            return browser.post(url, data).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(send, [client, other])) == [200, 409]
    expire()
    assert deliver_one() and not deliver_one()
    assert len(list(tmp_path.iterdir())) == 1


def test_disconnect(client, url):
    client.post(url, data)
    expire()
    with patch("django.core.mail.EmailMessage.send", side_effect=ConnectionError):
        assert deliver_one() and not deliver_one()
    assert Draft.objects.get().status == "unknown"


def test_shared_reply(client, url):
    from core.mail import ingest

    msg = ingest(b"From: a@example.test\nMessage-ID: <a@test>\n\nHello")
    first = client.post("/drafts/", {"reply": msg.pk}).url
    client.force_login(User.objects.create_user("other"))
    assert first == client.post("/drafts/", {"reply": msg.pk}).url
    assert "a@example.test" in client.get(first).content.decode()
