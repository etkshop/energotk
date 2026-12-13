from collections import defaultdict
from datetime import timedelta
from statistics import mean, median

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Invoice, Preferences, Presence, Thread, User


def label(user):
    return user.get_full_name() or user.username


def readers(thread, user):
    return [
        label(p.user)
        for p in Presence.objects.filter(
            thread=thread, seen__gt=timezone.now() - timedelta(minutes=2)
        )
        .exclude(user=user)
        .select_related("user")
    ]


@login_required
@require_POST
def heartbeat(request, pk):
    t = get_object_or_404(Thread, pk=pk)
    now = timezone.now()
    Presence.objects.filter(seen__lte=now - timedelta(minutes=2)).delete()
    if "idle" not in request.POST:
        Presence.objects.update_or_create(
            thread=t, user=request.user, defaults={"seen": now}
        )
    return JsonResponse(readers(t, request.user), safe=False)


def manager_for(client, owners):
    if client:
        return client.manager or owners.get(client.region.strip().casefold())


@login_required
def report(request, kind):
    users = list(User.objects.filter(is_active=True))
    data = Preferences.objects.filter(pk=1).values_list("data", flat=True).first() or {}
    owners = {
        r.strip().casefold(): u
        for u in users
        for r in data.get(f"user{u.pk}", "").splitlines()
        if r.strip()
    }
    rows = defaultdict(lambda: [0, 0, 0, 0])
    names = {
        u.pk: label(u)
        if sum(label(v) == label(u) for v in users) == 1
        else f"{label(u)} ({u.username})"
        for u in users
    }
    for name in names.values():
        rows[name] = [0, 0, 0, 0]

    def group(client):
        user = manager_for(client, owners)
        return rows[names.get(user.pk, label(user)) if user else "Без назначения"]

    times = []
    threads = Thread.objects.select_related("client__manager").prefetch_related(
        "message_set"
    )
    for t in threads if kind != "conversion" else ():
        start = None
        for msg in sorted(
            (m for m in t.message_set.all() if m.sent_at and m.sender),
            key=lambda m: m.sent_at,
        ):
            if msg.sender.lower() in {"sales@energotk.ru", "etk2001@mail.ru"}:
                if start:
                    times.append(((msg.sent_at - start).total_seconds() / 60, t.pk))
                    break
            elif not start:
                start = msg.sent_at
                group(t.client)[0] += 1
    delays = []
    total = paid = partial = 0
    bills = (
        Invoice.current()
        .select_related("client__manager", "thread__client__manager")
        .prefetch_related("allocation_set__payment")
    )
    for bill in bills if kind != "response-time" else ():
        row = group(bill.client or (bill.thread and bill.thread.client))
        total += 1
        row[1] += 1
        row[3] += bool(bill.shipment_confirmed_at)
        parts = list(bill.allocation_set.all())
        amount = sum(p.amount for p in parts)
        if bill.total and amount >= bill.total:
            paid += 1
            row[2] += 1
            if bill.issued and all(p.payment.paid_on for p in parts):
                balance = 0
                for part in sorted(parts, key=lambda p: p.payment.paid_on):
                    balance += part.amount
                    if balance >= bill.total:
                        delays.append((part.payment.paid_on - bill.issued).days)
                        break
        elif amount:
            partial += 1
    return render(
        request,
        "reports.html",
        dict(
            kind=kind,
            rows=dict(rows),
            paid=paid,
            total=total,
            partial=partial,
            rate=100 * paid / total if total else None,
            mean=mean(delays) if delays else None,
            median=median(d for d, _ in times) if times else None,
            worst=sorted(times, reverse=True)[:10],
        ),
    )
