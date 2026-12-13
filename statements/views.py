from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.management.base import CommandError
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods
from openpyxl.utils.exceptions import InvalidFileException

from core.models import Allocation, Invoice, Payment

from .management.commands.import_statements import import_bytes
from .matching import balance, outstanding, suggestions
from .models import PossibleDuplicate, Rejection, StatementRow


class Decision(forms.Form):
    action = forms.ChoiceField(
        choices=[("confirm", ""), ("reject", ""), ("manual", "")]
    )
    payment = forms.IntegerField(min_value=1)
    invoice = forms.IntegerField(min_value=1)
    remaining = forms.DecimalField(max_digits=18, decimal_places=2)
    amount = forms.DecimalField(
        max_digits=18, decimal_places=2, min_value=Decimal("0.01"), required=False
    )


@transaction.atomic
def decide(request):
    form = Decision(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Проверьте выбор счёта и сумму.")
    data = form.cleaned_data
    payment = get_object_or_404(Payment.objects.select_for_update(), pk=data["payment"])
    invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=data["invoice"])
    current = balance(payment)
    reason, choices = suggestions(payment)
    action = data["action"]
    if (
        current <= 0
        or data["remaining"] != current
        or (action != "manual" and invoice not in choices)
    ):
        return HttpResponseBadRequest("Обновите таблицу и проверьте остаток.")
    if action == "reject":
        Rejection.objects.get_or_create(
            payment=payment, invoice=invoice, defaults={"user": request.user}
        )
    else:
        amount = data["amount"]
        available = next(
            (i.total - i.paid for i in outstanding() if i == invoice), Decimal(0)
        )
        if not amount or amount > min(current, available):
            return HttpResponseBadRequest(
                "Сумма должна быть в пределах обоих остатков."
            )
        Allocation.objects.create(
            payment=payment,
            invoice=invoice,
            amount=amount,
            reason="Ручной выбор" if action == "manual" else reason,
            confirmed_by=request.user,
        )
    return redirect("statements")


@transaction.atomic
def resolve(request):
    pending = get_object_or_404(
        PossibleDuplicate.objects.select_for_update(),
        pk=request.POST["duplicate"],
        decision="",
    )
    decision = request.POST.get("decision")
    if decision not in ("new", "same"):
        return HttpResponseBadRequest()
    if decision == "new":
        original = pending.original
        payment = original.payment
        payment.pk = None
        payment.bank_key = sha256(pending.origin.encode()).hexdigest()
        payment.save(force_insert=True)
        StatementRow.objects.create(
            payment=payment, payer=original.payer, origin=pending.origin
        )
    pending.decision = decision
    pending.save()
    return redirect("statements")


@login_required
@require_http_methods(["GET", "POST"])
def review(request):
    notice = request.session.pop("statement_notice", "")
    if request.method == "POST" and (
        "statement" in request.FILES or "upload" in request.POST
    ):
        file = request.FILES.get("statement")
        try:
            if not file or file.size > 20 * 1024 * 1024:
                raise CommandError("Выберите выписку до 20 МБ.")
            extension = Path(file.name).suffix.lower()
            if extension == ".xlsx":
                with ZipFile(file) as workbook:
                    if (
                        sum(item.file_size for item in workbook.infolist())
                        > 100 * 1024 * 1024
                    ):
                        raise CommandError(
                            "Разделите большую выписку на несколько файлов."
                        )
                file.seek(0)
            count = import_bytes(file.read(), extension)
            request.session["statement_notice"] = f"Новых платежей: {count}"
        except CommandError as error:
            request.session["statement_notice"] = str(error)
        except (
            BadZipFile,
            InvalidFileException,
            OSError,
            KeyError,
            ValueError,
            SyntaxError,
            RuntimeError,
        ):
            request.session["statement_notice"] = "Не удалось прочитать файл выписки."
        return redirect("statements")
    if request.method == "POST":
        return resolve(request) if "duplicate" in request.POST else decide(request)
    invoices = outstanding()
    payments = list(
        Payment.objects.select_related("statementrow")
        .prefetch_related("allocation_set__invoice")
        .order_by("-paid_on", "pk")
    )
    for payment in payments:
        payment.left = balance(payment)
        if payment.left > 0:
            payment.reason, payment.candidates = suggestions(payment, invoices)
    return render(
        request,
        "statements.html",
        dict(
            notice=notice,
            payments=payments,
            invoices=invoices,
            pending=PossibleDuplicate.objects.filter(decision="").select_related(
                "original__payment"
            ),
        ),
    )
