from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render

from .models import Invoice, InvoiceItem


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
    form = Card(data, instance=invoice)
    form.fields["replaces"].queryset = records.exclude(pk=pk)
    items = Items(data, instance=invoice)
    if data is not None and form.is_valid() and items.is_valid():
        form.save()
        items.save()
        return redirect("invoice", pk=pk)
    return render(
        request, "invoices.html", dict(invoice=invoice, form=form, items=items)
    )
