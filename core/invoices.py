import re
import subprocess
from datetime import date
from decimal import Decimal

import pymupdf

from .models import InvoiceItem

MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
MONEY = r"(\d+(?: \d{3})*[,.]\d{2})"


def decimal(value):
    return Decimal(value.replace(" ", "").replace(",", "."))


def read_page(page):
    text = page.get_text()
    if text.strip():
        return text, False
    try:
        png = page.get_pixmap(dpi=260, colorspace=pymupdf.csGRAY).tobytes()
        return subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "rus+eng"],
            input=png,
            capture_output=True,
            check=True,
            timeout=45,
        ).stdout.decode(), True
    except (OSError, subprocess.SubprocessError):
        return "", True


def parse(raw):
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        pages = [read_page(page) for page in doc]
    text = "\n".join(t for t, _ in pages).replace("\xa0", " ")
    fields = {"number": ""}
    title = re.search(
        r"сч[её]т(?: на оплату)?\s*№\s*([\w/-]+)\s+от\s+(\d{1,2})[. ](\w+)[. ](\d{4})",
        text,
        re.I,
    )
    if title:
        number, d, m, y = title.groups()
        fields["number"] = number
        try:
            month = int(m) if m.isdigit() else MONTHS.index(m.lower()) + 1
            fields["issued"] = date(int(y), month, int(d))
        except ValueError:
            pass
    buyer = re.search(
        r"Покупатель:\s*(.{1,350}?),?\s+ИНН\s+(\d{10}(?:\d{2})?)\b", text, re.S | re.I
    )
    if buyer:
        fields.update(buyer=" ".join(buyer[1].split()), buyer_inn=buyer[2])
    for key, label in (
        ("total", "Итого с НДС"),
        ("vat", r"В т\.ч\. НДС(?: \(\d+%\))?"),
    ):
        value = re.search(label + r":\s*" + MONEY, text, re.I)
        if value:
            fields[key] = decimal(value[1])
    items = []
    pattern = (
        r"^\d+ +([\w/-]+)\n(.+?)\n([\d]+(?:[,.]\d+)?)\n[^\n]+\n" + MONEY + r"\n\d+%"
    )
    for sku, name, qty, price in re.findall(pattern, text, re.M):
        items.append(
            InvoiceItem(sku=sku, name=name, quantity=decimal(qty), price=decimal(price))
        )
    if not items and any(ocr for _, ocr in pages):
        scan_row = (
            r"^\s*\d+\s+[\]|]*([\w/-]+)\s+(.+?)\s+(\d+(?:[,.]\d+)?)[\]|]*\s+"
            r"\w+\.?\s+" + MONEY + r"\s+\d+%"
        )
        for sku, name, qty, price in re.findall(scan_row, text, re.M):
            items.append(
                InvoiceItem(
                    sku=sku, name=name, quantity=decimal(qty), price=decimal(price)
                )
            )
    return fields, items, any(ocr for _, ocr in pages)
