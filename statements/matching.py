import re
from decimal import Decimal

from django.db.models import Sum

from core.models import Invoice


def balance(payment):
    return payment.amount - (
        payment.allocation_set.aggregate(n=Sum("amount"))["n"] or Decimal(0)
    )


def outstanding():
    invoices = (
        Invoice.objects.exclude(
            pk__in=Invoice.objects.filter(replaces__isnull=False).values("replaces")
        )
        .select_related("client")
        .annotate(paid=Sum("allocation__amount", default=Decimal(0)))
        .order_by("pk")
    )
    for i in invoices:
        i.match_inn = i.buyer_inn or (i.client.inn if i.client else "")
    return [
        i for i in invoices if i.number and i.total is not None and i.total > i.paid
    ]


def suggestions(payment, invoices=None):
    remaining = balance(payment)
    rejected = set(payment.rejection_set.values_list("invoice_id", flat=True))
    pool = outstanding() if invoices is None else invoices
    eligible = [i for i in pool if i.pk not in rejected]
    # Only explicit invoice lists or standalone structured references, not dates/VAT.
    token = r"[\w/-]*\d[\w/-]*"
    marker = r"(?:\bсч[её]т(?:ам|ов|у|а)?\b\s*[:№#-]?|[№#])\s*"
    series = rf"{token}(?:\s*(?:[,;]|\bи\b)\s*[№#]?\s*{token})*"
    text = payment.purpose.casefold()
    numbers = {
        n
        for group in re.findall(marker + "(" + series + ")", text)
        for n in re.findall(token, group)
    }
    numbers.update(re.findall(r"(?<![\w/-])[^\W\d_]+-\d+(?![\w/-])", text))
    numbers.add(text.strip())
    matches = [i for i in eligible if i.number.casefold() in numbers]
    if matches:
        return "Номер счёта", matches
    same = [
        i for i in eligible if payment.payer_inn and i.match_inn == payment.payer_inn
    ]
    exact = [i for i in same if i.total - i.paid == remaining]
    if exact:
        return "ИНН + сумма", exact
    partial = [i for i in same if i.total - i.paid > remaining]
    if partial:
        return "ИНН + частичная сумма", partial
    return "Требует уточнения", []
