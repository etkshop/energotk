from io import StringIO
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import Payment, User

pytestmark = pytest.mark.django_db
sample = Path("statements/samples/example.mxl")
warning = "Не удалось распознать колонки в .mxl. Пожалуйста, попросите бухгалтера выгружать выписку в формате .xlsx или .csv"


def pilot(folder, errors):
    empty = folder / "empty"
    empty.mkdir()
    call_command(
        "import_real_data",
        mail_dir=empty,
        invoices_dir=empty,
        statements_dir=folder,
        stderr=errors,
    )


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1251", "utf-16"])
def test_mxl(tmp_path, encoding):
    (tmp_path / "test.MXL").write_text(sample.read_text(), encoding=encoding)
    pilot(tmp_path, StringIO())
    assert Payment.objects.count() == 2
    call_command("import_statements", str(tmp_path))
    assert Payment.objects.count() == 2
    payment = Payment.objects.get(payer_inn="0000000001")
    assert (
        str(payment.amount) == "1200.50" and payment.statementrow.reference == "00123"
    )
    assert payment.statementrow.payer == "ООО Пример"


@pytest.mark.parametrize(
    "bad", [b"MOXCEL\0\x08", b"<table><tr><td>X</td></tr></table>"]
)
def test_wrong_columns(tmp_path, bad):
    (tmp_path / "a.mxl").write_bytes(bad)
    (tmp_path / "b.mxl").write_bytes(sample.read_bytes())
    for method in (
        pilot,
        lambda path, errors: call_command(
            "import_statements", str(path), stderr=errors
        ),
    ):
        errors = StringIO()
        method(tmp_path, errors)
        assert warning in errors.getvalue()
        assert Payment.objects.count() == 2


def test_bad_row(tmp_path):
    path = tmp_path / "bad.mxl"
    path.write_text(sample.read_text().replace(">500<", ">?<"))
    with pytest.raises(CommandError):
        call_command("import_statements", str(path))
    assert not Payment.objects.exists()


def test_upload(client):
    client.force_login(User.objects.create_user("test"))

    def upload(path):
        return client.post(
            "/statements/",
            {"statement": SimpleUploadedFile(path.name, path.read_bytes())},
            follow=True,
        )

    assert "Новых платежей: 2" in upload(sample).content.decode()
    assert "Новых платежей: 0" in upload(sample).content.decode()
    assert (
        "Новых платежей: 5"
        in upload(Path("samples/statements/example.xlsx")).content.decode()
    )
