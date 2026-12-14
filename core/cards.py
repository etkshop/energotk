from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Sum
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render

from .business import bind, totals
from .models import Document, Invoice, InvoiceItem, Message


class Prior(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.number} · {obj.total} · {obj.document_set.first().filename}"


class Card(forms.ModelForm):
    replaces = Prior(queryset=Invoice.objects.none(), required=False, label="Заменяет")
    buyer_inn = forms.RegexField(
        r"^([0-9]{10}|[0-9]{12})$", required=False, label="ИНН покупателя"
    )
    issued = forms.DateField(
        required=False,
        label="Дата",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    vat = forms.DecimalField(
        required=False, min_value=0, label="НДС", decimal_places=2, max_digits=18
    )

    class Meta:
        model = Invoice
        fields = ["number", "issued", "buyer", "buyer_inn", "total", "vat", "replaces"]
        labels = {"number": "Номер", "buyer": "Покупатель", "total": "Сумма"}
        widgets = {"buyer": forms.TextInput(), "number": forms.TextInput()}

    def clean_replaces(self):
        previous = cursor = self.cleaned_data["replaces"]
        while cursor:
            if cursor.pk == self.instance.pk:
                raise forms.ValidationError("Нельзя создавать цикл замен.")
            cursor = cursor.replaces
        return previous

    def clean_total(self):
        value = self.cleaned_data["total"]
        paid = self.instance.allocation_set.aggregate(n=Sum("amount"))["n"] or 0
        if (value is None and paid) or (value is not None and value < paid):
            raise forms.ValidationError("Сумма меньше уже распределённой оплаты.")
        return value


Items = forms.inlineformset_factory(
    Invoice,
    InvoiceItem,
    fields=["sku", "name", "quantity", "price"],
    widgets={"sku": forms.TextInput(), "name": forms.TextInput()},
    extra=1,
)


@login_required
@transaction.atomic
def invoices(request, pk=None):
    records = (
        Invoice.objects.filter(document__kind="invoice")
        .distinct()
        .prefetch_related("document_set")
    )
    if not pk:
        return render(
            request, "invoices.html", {"records": records.order_by("-issued", "pk")}
        )
    data = request.POST if request.method == "POST" else None
    if data is not None:
        list(
            Invoice.objects.select_for_update()
            .order_by("pk")
            .values_list("pk", flat=True)
        )
    invoice = get_object_or_404(records, pk=pk)
    doc = invoice.document_set.filter(kind="invoice").first()
    candidates = (
        Message.objects.filter(candidate__document=doc)
        .order_by("thread_id", "pk")
        .distinct("thread_id")
    )
    versions = (
        records.filter(number=invoice.number, issued=invoice.issued)
        if invoice.number and invoice.issued
        else records.none()
    )
    if data is not None and "choose" in data:
        source = get_object_or_404(candidates, thread_id=data["choose"])
        doc.source, doc.chosen = source, True
        doc.save(update_fields=["source", "chosen"])
        bind(invoice, source.thread, source)
        return redirect("invoice", pk=pk)
    if data is not None and "version" in data:
        chosen = get_object_or_404(versions, pk=data["version"])
        versions.exclude(pk=chosen.pk).update(active_version=False)
        chosen.active_version = True
        chosen.save(update_fields=["active_version"])
        return redirect("invoice", pk=chosen.pk)
    form = Card(data, instance=invoice)
    form.fields["replaces"].queryset = records.exclude(pk=pk)
    items = Items(data, instance=invoice)
    if data is not None and form.is_valid() and items.is_valid():
        form.save()
        items.save()
        return redirect("invoice", pk=pk)
    return render(
        request,
        "invoices.html",
        dict(
            invoice=totals(invoice),
            form=form,
            items=items,
            candidates=candidates,
            versions=compare(versions),
            selected=versions.filter(active_version=True).count() == 1,
        ),
    )


def compare(versions):
    if len(versions) < 2:
        return []
    rows = []
    for bill in versions:
        values = [bill.buyer, bill.buyer_inn, bill.total, bill.vat]
        values.extend(
            f"{i.sku} · {i.name} · {i.quantity} × {i.price}"
            for i in bill.invoiceitem_set.order_by("pk")
        )
        rows.append(values)
    return [
        (
            bill,
            bill.document_set.filter(kind="invoice").first(),
            [
                (value, any(n >= len(other) or other[n] != value for other in rows))
                for n, value in enumerate(values)
            ],
        )
        for bill, values in zip(versions, rows)
    ]


@login_required
def pdf(request, pk):
    doc = get_object_or_404(Document, pk=pk, kind="invoice")
    return FileResponse(
        doc.pdf.open(), content_type="application/pdf", filename=doc.filename
    )
