from datetime import timedelta
from io import BytesIO

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone
from openpyxl import Workbook

from . import models as m

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(client):
    user = m.User.objects.create_user("ivan", first_name="Иван")
    client.force_login(user)
    return user


def test_reports(client, manager):
    now = timezone.now()
    buyer = m.Client.objects.create(name="Test", manager=manager)
    thread = m.Thread.objects.create(client=buyer)
    for i, sender in enumerate(["buyer@example.test", "sales@energotk.ru"]):
        m.Message.objects.create(
            thread=thread,
            sender=sender,
            sent_at=now + timedelta(minutes=i * 15),
            digest=str(i),
        )
    bill = m.Invoice.objects.create(
        thread=thread, issued=now.date(), total=100, shipment_confirmed_at=now
    )
    for i in [1, 3]:
        payment = m.Payment.objects.create(
            bank_key=str(i), paid_on=now.date() + timedelta(days=i), amount=50
        )
        m.Allocation.objects.create(
            payment=payment, invoice=bill, amount=50, reason="test"
        )
    assert client.get("/reports/funnel/").context["rows"]["Иван"] == [1, 0, 1, 1, 1]
    result = client.get("/reports/conversion/").context
    assert result["rate"] == 100 and result["mean"] == 3
    assert client.get("/reports/response-time/").context["median"] == 15


def test_presence(client, manager):
    t = m.Thread.objects.create()
    client.get(f"/thread/{t.pk}/")
    url = f"/presence/{t.pk}/"
    client.force_login(m.User.objects.create_user("other"))
    assert client.post(url).json() == ["Иван"]
    m.Presence.objects.filter(user=manager).update(
        seen=timezone.now() - timedelta(minutes=2)
    )
    assert client.post(url).json() == []


def test_settings(client, manager):
    page = client.get("/legacy/settings/")
    values = dict(
        page.context["form"].initial,
        days=5,
        domains="tk.example.test",
        template="{счёт}",
        csv=SimpleUploadedFile("a.csv", b"A\nB"),
        **{f"user{manager.pk}": "Москва"},
    )
    assert client.post("/legacy/settings/", values).status_code == 302
    assert m.UIState.objects.get(user=manager).state["days"] == 5
    book = Workbook()
    book.active.append(["C"])
    stream = BytesIO()
    book.save(stream)
    values["csv"] = SimpleUploadedFile("a.xlsx", stream.getvalue())
    values["skus"] = "A\nB"
    client.post("/legacy/settings/", values)
    config = m.Preferences.objects.get().data
    assert config["skus"] == "A\nB\nC" and config["template"] == "{счёт}"
    assert config[f"user{manager.pk}"] == "Москва"


@pytest.mark.django_db(transaction=True)
def test_backup(tmp_path, settings, monkeypatch):
    from django.db import connection

    assert connection.settings_dict["NAME"].startswith("test_")
    monkeypatch.chdir(tmp_path)
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.EMAIL_FILE_PATH = tmp_path / "outgoing"
    settings.MEDIA_ROOT.mkdir()
    sample = settings.MEDIA_ROOT / "demo.pdf"
    sample.write_bytes(b"sample")
    obj = m.Client.objects.create(name="backup")
    call_command("backup")
    obj.delete()
    sample.write_bytes(b"changed")
    call_command("restore", str(next((tmp_path / "backups").glob("*.zip"))))
    assert m.Client.objects.filter(name="backup").exists()
    assert sample.read_bytes() == b"sample"


def test_templates_and_quiet_hours(manager, client, settings):
    from unittest.mock import patch

    from .outbox.models import Draft
    from .preferences import templates

    settings.MOCK_API = False
    with patch("core.assistant.api", side_effect=AssertionError):
        assert client.post("/legacy/settings/", {"check": "1"}).context["check"]
    m.Preferences.objects.update_or_create(
        pk=1, defaults={"data": {"template": "{клиент} {счёт} {сумма}"}}
    )
    thread = m.Thread.objects.create(client=m.Client.objects.create(name="Тест"))
    msg = m.Message.objects.create(thread=thread, digest="test")
    m.Invoice.objects.create(number="AB", thread=thread, total=50)
    assert templates(Draft(reply=msg))["Ответ"] == "Тест AB 50.00"
    m.Reminder.objects.create(
        user=manager, message=msg, due=timezone.now() - timedelta(days=1)
    )
    state = m.UIState.objects.get(user=manager)
    state.state = {"start": "22:00", "end": "08:00", "digest": "09:00"}
    state.save()
    with patch("core.queues.timezone.localtime") as clock:
        clock.return_value.strftime.return_value = "23:30"
        assert not client.get("/alerts/").json()
        clock.return_value.strftime.return_value = "09:00"
        response = client.get("/alerts/")
        assert response.json() and response["X-Digest"] == "1"


def test_pilot_reports(client, manager):
    now = timezone.now()
    t = m.Thread.objects.create()
    m.Message.objects.create(
        thread=t,
        digest="in",
        sender="buyer@example.test",
        sent_at=now - timedelta(hours=2),
    )
    assert not t.is_request
    for value in (True, False, True):
        client.post("/queues/", {"thread": t.pk, "flag": "is_request"})
        t.refresh_from_db()
        assert t.is_request == value
    assert client.get("/reports/funnel/").context["totals"] == [1, 1, 0, 0, 0]
    response = client.get("/reports/response-time/").context
    assert response["median"] is None
    age, pk = response["unanswered"][0]
    assert pk == t.pk and 120 <= age < 121
    m.Message.objects.create(
        thread=t, digest="out", sender="sales@energotk.ru", sent_at=now
    )
    response = client.get("/reports/response-time/").context
    assert response["median"] == 120 and not response["unanswered"]


def test_partial_and_full(client, manager):
    today = timezone.localdate()
    a, b = [
        m.Invoice.objects.create(
            number=str(n), total=100, issued=today - timedelta(days=5)
        )
        for n in range(2)
    ]
    for i, (bill, amount) in enumerate([(a, 60), (b, 25), (a, 50), (a, 1)]):
        p = m.Payment.objects.create(
            bank_key=str(i), amount=amount, paid_on=today - timedelta(days=3 - i)
        )
        m.Allocation.objects.create(
            payment=p, invoice=bill, amount=amount, reason="test"
        )
    result = client.get("/reports/conversion/").context
    assert result["rate"] == result["partial_rate"] == 50
    assert result["coverage"] == [(a, today - timedelta(days=1))]
    assert result["mean"] == 4
