import pytest
from django.core.management import call_command

from .models import Action, User


@pytest.mark.django_db
def test_personal_flags(client):
    assert client.get("/demo/").status_code == 302
    call_command("seed")
    first, second = User.objects.order_by("pk")[:2]
    client.force_login(first)
    for flag in ("star", "wait", "bell", "done"):
        data = {"row": "1", "flag": flag, "active": "1"}
        assert client.post("/demo/", data).status_code == 200
        assert client.post("/demo/", data).status_code == 200
    assert len(client.get("/demo/").context["marks"]["1"]) == 4
    assert Action.objects.filter(entity="core_uistate", actor=first).exists()
    assert client.post("/demo/", {**data, "flag": "other"}).status_code == 400
    client.force_login(second)
    assert "1" not in client.get("/demo/").context["marks"]
    client.force_login(first)
    client.post("/demo/", {**data, "active": "0"})
    assert "done" not in client.get("/demo/").context["marks"]["1"]


@pytest.mark.django_db
def test_reply(client, monkeypatch):
    from . import demo
    from .models import UIState

    user = User.objects.create_user("test")
    client.force_login(user)
    for flag in demo.FLAGS:
        client.post("/demo/", {"row": "1", "flag": flag, "active": "1"})
    monkeypatch.setitem(demo.LATEST, "1", "reply")
    assert client.get("/demo/").context["marks"]["1"] == ["star"]
    assert UIState.objects.get(user=user).state["bells"] == ["message-1"]
