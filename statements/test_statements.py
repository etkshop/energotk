import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from openpyxl import load_workbook

from core.models import Action, Allocation, Invoice, Payment, User

from .matching import suggestions

pytestmark = pytest.mark.django_db


@pytest.fixture
def review(client):
    call_command("loaddata", "example_invoices", verbosity=0)
    call_command("import_statements")
    client.force_login(User.objects.create_user("test"))

    def post(amount, invoice, part, action="confirm", remaining=None):
        payment = Payment.objects.get(amount=amount)
        return client.post(
            "/statements/",
            dict(
                payment=payment.pk,
                invoice=invoice,
                amount=part,
                action=action,
                remaining=remaining or amount,
            ),
        )

    return post


def candidates(amount):
    return [i.pk for i in suggestions(Payment.objects.get(amount=amount))[1]]


def test_number_and_repeat(review):
    assert candidates(1000) == [1]
    assert review(1000, 1, 1000).status_code == 302
    call_command("import_statements")
    assert Payment.objects.count() == 5
    assert Allocation.objects.get().amount == 1000
    assert Action.objects.get(entity="core_allocation").actor.username == "test"


def test_partial(review):
    assert candidates(300) == [2]
    review(300, 2, 300)
    assert suggestions(Payment.objects.get(amount=700))[0] == "ИНН + сумма"
    review(700, 2, 700)
    assert sum(a.amount for a in Invoice.objects.get(pk=2).allocation_set.all()) == 1000


def test_split_and_stale(review):
    assert candidates(1500) == [3, 4]
    assert review(1500, 3, 501).status_code == 400
    assert review(1500, 3, 500).status_code == 302
    assert review(1500, 4, 500).status_code == 400
    assert review(1500, 4, 1000, remaining=1000).status_code == 302
    assert sum(a.amount for a in Allocation.objects.all()) == 1500


def test_ambiguous_and_reject(review, client):
    assert candidates(600) == [5, 6]
    page = client.get("/statements/").content.decode()
    assert "ЭТ-105" in page and "ЭТ-106" in page
    assert not Allocation.objects.exists()
    assert review(600, 5, 600, "reject").status_code == 302
    assert candidates(600) == [6]
    assert not Allocation.objects.exists()


def test_invalid_row_rolls_back(tmp_path):
    book = load_workbook("samples/statements/example.xlsx")
    book.active["B4"] = "1,001"
    book.save(tmp_path / "bad.xlsx")
    with pytest.raises(CommandError):
        call_command("import_statements", str(tmp_path))
    assert not Payment.objects.exists()


def test_number_priority_and_manual_choice(review):
    payment = Payment.objects.get(amount=600)
    payment.purpose = "Счёт № ЭТ-101 от 10.12.2026, НДС 20%"
    payment.save()
    Invoice.objects.create(number="2026", total=600)
    assert candidates(600) == [1]
    assert review(600, 6, 600, "manual").status_code == 302
    assert Allocation.objects.get().reason == "Ручной выбор"


def test_second_file_same_rows(review, tmp_path):
    book = load_workbook("samples/statements/example.xlsx")
    book.active["B2"] = "1 000,00"
    book.save(tmp_path / "second.xlsx")
    call_command("import_statements", str(tmp_path))
    assert Payment.objects.count() == 5


def test_identity_and_duplicate(tmp_path, client):
    from .models import PossibleDuplicate

    book = load_workbook("samples/statements/example.xlsx")
    sheet = book.active
    sheet.delete_rows(3, 4)
    sheet.append([c.value for c in sheet[2]])
    path = tmp_path / "id.xlsx"
    book.save(path)
    call_command("import_statements", str(path))
    assert Payment.objects.count() == 1
    pending = PossibleDuplicate.objects.get()
    client.force_login(User.objects.create_user("reviewer"))
    client.post("/statements/", {"duplicate": pending.pk, "decision": "new"})
    call_command("import_statements", str(path))
    assert Payment.objects.count() == 2
    sheet["F1"] = "УИН"
    sheet["F2"] = "0000123"
    sheet["F3"] = "0000124"
    book.save(path)
    for _ in range(2):
        call_command("import_statements", str(path))
    assert Payment.objects.count() == 4
