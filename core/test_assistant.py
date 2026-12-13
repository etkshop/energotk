from pathlib import Path
from unittest.mock import patch

import pytest

from .mail import ingest
from .models import Client, User
from .outbox.models import Draft

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def login(client, settings):
    client.force_login(User.objects.create_user("test"))
    settings.MOCK_API = True


def test_sample(client):
    msg = ingest(next(Path("samples/mail").glob("Заявка *.eml")).read_bytes())
    url = f"/assistant/{msg.thread_id}/"
    page = client.post(url)
    result = page.context["result"]
    assert f'action="{url}"' in page.content.decode()
    assert len(result["summary"]) == 3 and result["items"][0][0] == "Контактор"
    assert result["reply"].startswith("Здравствуйте")
    assert not Draft.objects.exists()
    with patch("core.assistant.analyze", side_effect=AssertionError):
        assert client.post(url).context["result"] == result
    assert client.post(url, {"draft": page.context["key"]}).status_code == 302
    assert Draft.objects.get().status == "draft"


def test_sources_and_outage(client, settings):
    settings.MOCK_API = False
    settings.AI_API_KEY = "test"
    settings.AI_MODEL = "test"
    msg = ingest(
        "Content-Type: text/plain; charset=utf-8\nFrom: a@example.test\n\nТК: Пример\nАдрес: Город\nПолучатель: Иван".encode()
    )
    with patch("core.assistant.api", side_effect=TimeoutError):
        page = client.post(f"/assistant/{msg.thread_id}/")
    assert "AI недоступен" in page.content.decode()
    assert len(page.context["result"]["delivery"]) == 3
    assert f"#m{msg.pk}" in page.content.decode()


@pytest.mark.parametrize("inn", ["0000000001", "0000000002"])
def test_clients(client, inn):
    obj = Client.objects.create(inn=inn, name="Тест")
    url = f"/clients/{obj.pk}/"
    page = client.post(url, {"lookup": "1"})
    obj.refresh_from_db()
    assert obj.fetched_at and obj.registry["inn"] == inn and obj.name == "Тест"
    assert client.post(url, page.context["form"].initial).status_code == 302
    obj.refresh_from_db()
    assert obj.kpp and obj.ogrn and obj.region and obj.address and obj.status


def test_manual(client, settings):
    settings.MOCK_API = False
    settings.DADATA_TOKEN = None
    obj = Client.objects.create(inn="0000000003", name="Тест")
    url = f"/clients/{obj.pk}/"
    assert "DaData недоступна" in client.post(url, {"lookup": "1"}).content.decode()
    client.post(url, {"name": "Вручную", "inn": obj.inn, "region": "Москва"})
    obj.refresh_from_db()
    assert obj.region == "Москва" and not obj.fetched_at


def test_cascade_and_invalid_source(client, settings):
    import json

    settings.MOCK_API = False
    settings.AI_MODEL = "small"
    settings.AI_STRONG_MODEL = "large"
    settings.AI_API_KEY = "test"
    msg = ingest(b"From: a@example.test\n\nExample")
    url = f"/assistant/{msg.thread_id}/"

    def response(**content):
        return {"choices": [{"message": {"content": json.dumps(content)}}]}

    valid = dict(
        summary=["a", "b", "c"],
        reply="Hi",
        items=[],
        delivery=[["ТК", "Example", msg.pk]],
    )
    with patch(
        "core.assistant.api",
        return_value=response(**dict(valid, delivery=[["ТК", "Fake", msg.pk]])),
    ):
        assert client.post(url).context["offline"]
    with patch(
        "core.assistant.api", side_effect=[response(low=True), response(**valid)]
    ) as mock:
        assert client.post(url).context["result"]["reply"] == "Hi"
        assert [c.args[3]["model"] for c in mock.call_args_list] == ["small", "large"]


def test_branch_choice_and_cache(client, settings):
    settings.MOCK_API = False
    settings.DADATA_TOKEN = "test"
    inn = "0000000003"
    obj = Client.objects.create(inn=inn, name="Test")
    url = f"/clients/{obj.pk}/"
    data = dict(
        inn=inn,
        kpp="123456789",
        ogrn="0000000000003",
        state={"status": "ACTIVE"},
        address={"value": "Москва", "data": {"region_with_type": "г Москва"}},
    )
    company = dict(value="Тест", data=data)
    with patch("core.assistant.api", return_value=dict(suggestions=[company])) as mock:
        client.post(url, {"lookup": "1"})
        assert mock.call_args.args[3] == {"query": inn}
    obj.refresh_from_db()
    stamp = obj.fetched_at
    assert stamp and obj.registry["region"] == "г Москва"
    with patch("core.assistant.api", return_value=dict(suggestions=[company, company])):
        page = client.post(url, {"lookup": "1"})
    obj.refresh_from_db()
    assert obj.fetched_at == stamp and obj.name == "Test"
    token = page.context["branches"][1][1]
    client.post(url, {"branch": token})
    obj.refresh_from_db()
    assert obj.kpp == "123456789" and obj.name == "Тест"


def test_selection(client):
    from .models import Action, Message

    msg = ingest(b"From: a@example.test\n\nprivate")
    last = Message.objects.create(thread=msg.thread, digest="last", body="ok")
    url = f"/assistant/{msg.thread_id}/"
    with patch("core.assistant.analyze", return_value=None) as analyze:
        client.post(url)
        assert list(analyze.call_args.args[0]) == [last.pk]
    client.post(url, {"mail": [msg.pk]})
    log = Action.objects.get(operation="AI_MOCK")
    assert log.object_id == msg.pk and log.actor.username == "test"
    assert client.post(url, {"mail": ["99999"]}).status_code == 400
