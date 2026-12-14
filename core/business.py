import logging
import re
from datetime import timedelta
from email.utils import getaddresses
from hashlib import sha256
from html import escape

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Exists, Max, Min, OuterRef, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import (
    Allocation,
    Client,
    Contact,
    Document,
    Invoice,
    Message,
    Preferences,
    UIState,
)
from .outbox.models import Draft

PUBLIC = {
    "mail.ru",
    "gmail.com",
    "yandex.ru",
    "ya.ru",
    "bk.ru",
    "list.ru",
    "inbox.ru",
    "outlook.com",
    "hotmail.com",
    "rambler.ru",
    "icloud.com",
    "yahoo.com",
}
CARRIERS = {
    "dellin.ru": "Деловые Линии",
    "cdek.ru": "СДЭК",
    "pecom.ru": "ПЭК",
    "g-t-d.com": "КИТ",
}
LOG = logging.getLogger(__name__)


def domains():
    prefs = Preferences.objects.filter(pk=1).first()
    return {
        **CARRIERS,
        **{
            d: CARRIERS.get(d, d)
            for d in (prefs.data.get("domains", "") if prefs else "").lower().split()
        },
    }


def company(thread, addresses):
    from .mailboxes import ADDRESSES

    external = {}
    transport = domains()
    for name, address in addresses:
        address = address.casefold()
        try:
            validate_email(address)
        except ValidationError:
            continue
        domain = address.split("@")[-1]
        if (
            address in ADDRESSES
            or domain == "energotk.ru"
            or address == "manager@example.test"
            or domain in transport
        ):
            continue
        external[address] = (domain, name)
    if not external:
        return
    known = list(
        Contact.objects.filter(email__in=external)
        .values_list("client_id", flat=True)
        .distinct()
    )
    keys = {a if d in PUBLIC else d for a, (d, _) in external.items()}
    if len(keys) != 1 or len(known) > 1:
        return
    email = next(iter(external))
    domain = external[email][0]
    client = thread.client
    if known:
        if client and client.pk != known[0]:
            return
        client = Client.objects.get(pk=known[0])
    elif client:
        if client.domain != domain or domain in PUBLIC:
            return
    elif domain in PUBLIC:
        client = Client.objects.create(name=email)
    else:
        client, _ = Client.objects.get_or_create(
            domain=domain, defaults={"name": domain}
        )
    for address, (_, name) in external.items():
        Contact.objects.get_or_create(
            email=address, defaults=dict(client=client, name=name[:200])
        )
    if not thread.client_id:
        thread.client = client
        thread.save(update_fields=["client"])


def remember(msg, sender_name=""):
    from .invoices import parse
    from .management.commands.import_invoices import store

    if msg.conflict:
        return
    addresses = (
        getaddresses([msg.recipients])
        if msg.is_outgoing
        else [(sender_name, msg.sender)]
    )
    numbers = set(
        re.findall(
            r"(?i)\bИНН(?:\s*/\s*КПП)?[\s:№–—-]*(\d{10}(?:\d{2})?)\b",
            msg.subject + "\n" + msg.body,
        )
    )
    attachments = []
    if msg.is_outgoing:
        for part in msg.part_set.all():
            if part.mime != "application/pdf" and not part.name.lower().endswith(
                ".pdf"
            ):
                continue
            raw = bytes(part.data)
            if b"%PDF-" not in raw[:1024]:
                continue
            try:
                parsed = parse(raw)
            except Exception as exc:
                LOG.warning("PDF #%s: %s", part.pk, type(exc).__name__)
                continue
            if parsed[0].get("buyer_inn"):
                numbers.add(parsed[0]["buyer_inn"])
            attachments.append((part, raw, parsed))
    if not msg.manual_client_id and not msg.review_inns:
        domains_in_mail = {addr.lower().partition("@")[2] for _, addr in addresses}
        known = (
            Client.objects.filter(domain__in=domains_in_mail)
            .exclude(inn="")
            .values_list("inn", flat=True)
        )
        mismatches = sorted({n for inn in known for n in numbers if n != inn})
        if mismatches:
            msg.review_inns = mismatches
            msg.save(update_fields=["review_inns"])
        else:
            company(msg.thread, addresses)
    for part, raw, parsed in attachments:
        store(part, sha256(raw).hexdigest(), {msg}, attachment=raw, parsed=parsed)


class Resolution(forms.Form):
    customer = forms.ModelChoiceField(Client.objects.order_by("name"), required=False)
    name = forms.CharField(max_length=250, required=False)
    inn = forms.RegexField(r"^[0-9]{10}([0-9]{2})?$", required=False)


@login_required
@require_POST
@transaction.atomic
def resolve_company(request, pk):
    msg = get_object_or_404(Message.objects.select_for_update(), pk=pk)
    form = Resolution(request.POST)
    if not msg.review_inns or not form.is_valid():
        return HttpResponseBadRequest("Проверьте выбор организации и ИНН.")
    values = form.cleaned_data
    customer = values["customer"]
    if not customer:
        if not values["name"] or not values["inn"]:
            return HttpResponseBadRequest("Введите название и ИНН.")
        customer = Client.objects.create(name=values["name"], inn=values["inn"])
    msg.manual_client = customer
    msg.review_inns = []
    msg.save(update_fields=["manual_client", "review_inns"])
    thread = msg.thread
    if not thread.client_id and not thread.message_set.exclude(pk=msg.pk).exists():
        thread.client = customer
        thread.save(update_fields=["client"])
    for doc in msg.document_set.filter(kind="invoice"):
        bind(doc.invoice, thread, msg)
    return redirect(f"/mail/{msg.pk}/")


def bind(invoice, thread, source=None):
    customer = thread.client if thread else None
    if source and source.review_inns:
        customer = None
    elif source and source.manual_client_id:
        customer = source.manual_client
    if (
        customer
        and customer.inn
        and invoice.buyer_inn
        and customer.inn != invoice.buyer_inn
    ):
        customer = None
    if customer and not customer.inn and invoice.buyer_inn:
        customer.inn = invoice.buyer_inn
        if customer.name == customer.domain or "@" in customer.name:
            customer.name = invoice.buyer or customer.name
        customer.save(update_fields=["inn", "name"])
    invoice.thread = thread
    invoice.client = customer
    invoice.save(update_fields=["thread", "client"])


def carriers(messages):
    names = domains()
    found = {}
    for m in messages.only("sender", "subject", "body").order_by("sent_at", "pk"):
        domain = m.sender.lower().partition("@")[2]
        if domain in names:
            found[names[domain]] = m.pk
        for match in re.finditer(
            r"\b(Деловые линии|СДЭК|ПЭК|Boxberry|Байкал Сервис|ТК Кит)\b",
            m.subject + " " + m.body,
            re.I,
        ):
            value = match[0]
            found[
                next(
                    (v for v in CARRIERS.values() if v.lower() == value.lower()), value
                )
            ] = m.pk
    return found


def totals(bill):
    paid = bill.allocation_set.aggregate(n=Sum("amount", default=0))["n"]
    if bill.total:
        bill.balance = bill.total - paid
        bill.covered = paid >= bill.total
        bill.received = paid
    return bill


def panel(thread, selected=None):
    if not thread:
        return {}
    customer = thread.client
    if selected:
        customer = None if selected.review_inns else selected.manual_client or customer
    bills = (
        Invoice.current()
        .filter(Exists(Document.objects.filter(invoice=OuterRef("pk"), kind="invoice")))
        .exclude(number="")
        .order_by("-issued", "-pk")
    )
    scoped = bills.filter(thread=thread)
    if selected and (selected.manual_client_id or selected.review_inns):
        scoped = scoped.filter(document__source=selected)
    linked = [totals(b) for b in scoped]
    context = dict(
        customer=customer, linked=linked, transport=carriers(thread.message_set.all())
    )
    if customer:
        mail = Message.objects.filter(
            Q(manual_client=customer) | Q(thread__client=customer, manual_client=None),
            review_inns=[],
        )
        context.update(
            history=mail.aggregate(
                first=Min("sent_at"), last=Max("sent_at"), count=Count("pk")
            ),
            recent=bills.filter(client=customer).exclude(thread=thread)[:5],
            routes=carriers(mail.order_by("sent_at", "pk")),
        )
    return context


def threshold(user):
    pref = UIState.objects.filter(user=user).first()
    return pref.state.get("days", 3) if pref else 3


def unpaid(user):
    days = threshold(user)
    recent = Message.objects.annotate(
        activity=Coalesce("sent_at", "imported_at")
    ).filter(
        thread=OuterRef("thread_id"), activity__gt=timezone.now() - timedelta(days=days)
    )
    return (
        Invoice.current()
        .filter(
            issued__lte=timezone.localdate() - timedelta(days=days - 1), total__gt=0
        )
        .exclude(number="")
        .filter(
            ~Exists(recent), ~Exists(Allocation.objects.filter(invoice=OuterRef("pk")))
        )
        .select_related("client", "thread")
        .order_by("issued")
    )


@login_required
def late(request):
    return render(
        request,
        "late.html",
        dict(late=unpaid(request.user), days=threshold(request.user)),
    )


@login_required
@require_POST
def remind(request, pk):
    bill = get_object_or_404(unpaid(request.user), pk=pk)
    original = (
        bill.thread.message_set.filter(is_outgoing=False)
        .exclude(sender="")
        .order_by("-sent_at", "-pk")
        .first()
        if bill.thread
        else None
    )
    contacts = list(bill.client.contacts.all()[:2]) if bill.client else []
    recipient = (
        original.sender
        if original
        and bill.client
        and bill.client.contacts.filter(email=original.sender).exists()
        else contacts[0].email
        if len(contacts) == 1
        else ""
    )
    source = (
        bill.thread.message_set.exclude(message_id="")
        .order_by("-sent_at", "-pk")
        .first()
        if bill.thread
        else None
    )
    if source and Draft.objects.filter(reply=source).exclude(status="sent").exists():
        source = None
    item = Draft.objects.create(
        reply=source,
        recipient=recipient,
        subject=f"Оплата счёта №{bill.number}"[:255],
        body=f"<p>Добрый день!</p><p>Подскажите, пожалуйста, когда планируется оплата счёта №{escape(bill.number)} от {bill.issued:%d.%m.%Y} на сумму {bill.total} ₽?</p>",
    )
    return redirect("editor", pk=item.pk)


Contacts = forms.inlineformset_factory(
    Client,
    Contact,
    fields=["name", "email", "phone", "position"],
    extra=1,
    labels=dict(name="Имя", email="Email", phone="Телефон", position="Должность"),
)


@login_required
def contacts(request, pk):
    obj = get_object_or_404(Client, pk=pk)
    formset = Contacts(request.POST or None, instance=obj)
    if formset.is_valid():
        formset.save()
        return redirect("client", pk=pk)
    return render(request, "contacts.html", dict(customer=obj, contacts=formset))
