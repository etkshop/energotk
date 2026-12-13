from email.message import EmailMessage
from io import StringIO
from pathlib import Path
from shutil import copyfile

import pytest
from django.core.management import call_command

from .models import Document, Message, Payment


@pytest.mark.django_db
def test_import_real_data(tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path / "stored"
    args = []
    for name, ext in [("invoices", "pdf"), ("mail", "eml"), ("statements", "xlsx")]:
        directory = tmp_path / name
        directory.mkdir()
        args.extend([f"--{name}-dir", str(directory)])
        (directory / f"0-private.{ext}").write_bytes(b"bad")
        sample = next((Path("samples") / name).glob("*." + ext))
        copyfile(sample, directory / ("sample." + ext.upper()))
    msg = EmailMessage()
    msg["From"] = "sales@energotk.ru"
    msg.add_attachment(
        (tmp_path / "invoices/sample.PDF").read_bytes(),
        maintype="application",
        subtype="pdf",
    )
    (tmp_path / "mail/out.eml").write_bytes(msg.as_bytes())
    for i in range(2):
        errors = StringIO()
        call_command("import_real_data", *args, stderr=errors)
        assert errors.getvalue().count("Пропущен") == 3
        assert "private" not in errors.getvalue()
        doc = Document.objects.get()
        assert doc.invoice.number and doc.invoice.thread_id == doc.source.thread_id
        assert Message.objects.count() == 2
        if not i:
            count = Payment.objects.count()
        assert Payment.objects.count() == count > 0
