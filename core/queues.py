from collections import Counter, defaultdict

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Sum
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .business import carriers, unpaid
from .models import Document, Invoice, Message, Reminder, Thread, ThreadMark, UIState


def dashboard(user, threads, active):
    state = UIState.objects.filter(user=user).first()
    days = state.state.get("days", 3) if state else 3
    labels = {
        "inbox": "Входящие",
        "all": "Все письма",
        "new": "Новые заявки",
        "waiting": "Жду ответа",
        "carrier": "Оплачено без ТК",
        "late": f"Без оплаты {days} дн.",
        "upd": "Без УПД",
        "reminders": "Напоминания",
    }
    groups = {labels["late"]: [], labels["carrier"]: [], "Отгружено без УПД": []}
    late_ids = set(unpaid(user).values_list("pk", flat=True))
    flags = defaultdict(set)
    linked = set(Invoice.objects.values_list("thread_id", flat=True))
    bills = (
        Invoice.current()
        .select_related("thread")
        .annotate(
            paid=Sum("allocation__amount", default=0),
            upd=Exists(Document.objects.filter(invoice=OuterRef("pk"), kind="upd")),
        )
    )
    for bill in bills:
        tags = flags[bill.thread_id]
        if bill.pk in late_ids:
            tags.add("late")
            groups[labels["late"]].append(bill)
        if (
            bill.total
            and bill.paid >= bill.total
            and not bill.shipment_confirmed_at
            and not (
                bill.thread
                and (bill.thread.carrier or carriers(bill.thread.message_set.all()))
            )
        ):
            tags.add("carrier")
            groups[labels["carrier"]].append(bill)
        if bill.shipment_confirmed_at:
            if not bill.upd:
                groups["Отгружено без УПД"].append(bill)
        if not bill.upd and bill.total and bill.paid >= bill.total:
            tags.add("upd")
    reminders = defaultdict(list)
    for alarm in (
        Reminder.objects.filter(user=user).select_related("message").order_by("due")
    ):
        reminders[alarm.message.thread_id].append(alarm)
    personal = {m.thread_id: m for m in ThreadMark.objects.filter(user=user)}
    counts = Counter()
    visible = []
    incoming = set(
        Message.objects.filter(is_outgoing=False).values_list("thread_id", flat=True)
    )
    for t in threads:
        if t.pk not in incoming:
            counts["all"] += 1
            if active == "all":
                t.alarms = reminders[t.pk]
                t.mark = personal.get(t.pk)
                visible.append(t)
            continue
        t.mark = personal.get(t.pk)
        t.alarms = reminders[t.pk]
        queues = {"inbox", "all"}
        if t.alarms:
            queues.add("reminders")
        if not (t.mark and t.mark.done):
            queues.update(flags[t.pk] if t.pk in linked else {"new"})
            if t.mark and t.mark.waiting:
                queues.add("waiting")
        counts.update(queues)
        if active in queues:
            visible.append(t)
    return dict(
        threads=visible,
        counts=counts,
        days=days,
        groups=groups,
        active=active,
        queues=[(key, label, counts[key]) for key, label in labels.items()],
    )


@login_required
def digest(request):
    return render(request, "digest.html", dashboard(request.user, [], "all"))


@login_required
def alerts(request):
    state = (
        UIState.objects.filter(user=request.user)
        .values_list("state", flat=True)
        .first()
        or {}
    )
    clock = timezone.localtime().strftime("%H:%M")
    start, end = state.get("start", "00:00"), state.get("end", "00:00")
    if start <= clock < end or (start > end and (clock >= start or clock < end)):
        return JsonResponse([], safe=False)
    due = Reminder.objects.filter(
        user=request.user, due__lte=timezone.now()
    ).select_related("message")
    response = JsonResponse(
        [
            dict(
                message=r.message_id,
                thread=r.message.thread_id,
                subject=r.message.subject,
                id=r.pk,
            )
            for r in due.order_by("due")
        ],
        safe=False,
    )
    if clock == state.get("digest", "09:00"):
        response["X-Digest"] = "1"
    return response


@login_required
@require_POST
@transaction.atomic
def update(request):
    data = request.POST
    user = request.user
    try:
        if "days" in data:
            days = forms.IntegerField(min_value=1, max_value=3650).clean(data["days"])
            state, _ = UIState.objects.select_for_update().get_or_create(user=user)
            state.state["days"] = days
            state.save()
        elif "remove" in data:
            get_object_or_404(Reminder, user=user, pk=data["remove"]).delete()
        elif "message" in data:
            msg = get_object_or_404(
                Message.objects.select_for_update(), pk=data["message"]
            )
            due = forms.DateTimeField().clean(data.get("due"))
            Reminder.objects.get_or_create(user=user, message=msg, due=due)
        elif "ship" in data:
            bill = get_object_or_404(
                Invoice.objects.select_for_update(), pk=data["ship"]
            )
            bill.shipment_confirmed_at = (
                None if bill.shipment_confirmed_at else timezone.now()
            )
            bill.save(update_fields=["shipment_confirmed_at"])
        else:
            t = get_object_or_404(
                Thread.objects.select_for_update(), pk=data.get("thread")
            )
            flag = data.get("flag")
            if flag not in ("waiting", "done", "carrier", "is_request"):
                return HttpResponseBadRequest()
            obj = (
                t
                if flag in ("carrier", "is_request")
                else ThreadMark.objects.get_or_create(user=user, thread=t)[0]
            )
            setattr(obj, flag, not getattr(obj, flag))
            obj.save(update_fields=[flag])
    except (ValueError, ValidationError):
        return HttpResponseBadRequest("Проверьте дату и параметры.")
    pk = request.GET.get("open", "")
    path = f"/thread/{pk}/" if pk.isdecimal() else "/"
    return redirect(path + "?" + request.GET.urlencode())
