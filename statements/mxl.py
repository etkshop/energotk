from bs4 import BeautifulSoup
from bs4.exceptions import ParserRejectedMarkup
from django.core.management.base import CommandError


class MxlColumnsError(CommandError):
    def __init__(self):
        super().__init__(
            "Не удалось распознать колонки в .mxl. Пожалуйста, попросите бухгалтера выгружать выписку в формате .xlsx или .csv"
        )


def decode(raw):
    if raw.startswith(b"MOXCEL"):
        raise MxlColumnsError()
    for encoding in (
        ("utf-8-sig", "utf-16", "cp1251")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
        else ("utf-8-sig", "cp1251")
    ):
        try:
            return raw.decode(encoding)
        except UnicodeError:
            continue
    raise MxlColumnsError()


def table_rows(raw, required):
    html = decode(raw)
    if "<table" not in html.lower():
        raise MxlColumnsError()
    try:
        soup = BeautifulSoup(html, "html.parser")
    except ParserRejectedMarkup as error:
        raise MxlColumnsError() from error
    matches = []
    for table in soup.find_all("table"):
        if table.find("table"):
            continue
        rows = []
        for tr in table.find_all("tr"):
            cells = tr.find_all(["th", "td"], recursive=False)
            values = [" ".join(c.get_text(" ", strip=True).split()) for c in cells]
            if not any(values):
                continue
            if not rows:
                headers = [s.casefold() for s in values]
                if not all(headers.count(h) == 1 for h in required):
                    continue
            # A shifted amount or identifier must never be guessed.
            if (rows and len(values) != len(rows[0])) or any(
                c.get(k, "1") != "1" for c in cells for k in ("rowspan", "colspan")
            ):
                raise MxlColumnsError()
            rows.append(values)
        if rows:
            matches.append(rows)
    if len(matches) != 1:
        raise MxlColumnsError()
    return iter(matches[0])
