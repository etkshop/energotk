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
    rows = defaultdict(lambda: [0] * 5)
    names = {
        u.pk: label(u)
        if sum(label(v) == label(u) for v in users) == 1
        else f"{label(u)} ({u.username})"
        for u in users
    }
    for name in names.values():
        rows[name] = [0] * 5

    def group(client):
        user = manager_for(client, owners)
        return rows[names.get(user.pk, label(user)) if user else "Без назначения"]

    times = []
    unanswered = []
    now = timezone.now()
    threads = Thread.objects.select_related("client__manager").prefetch_related(
        "message_set"
    )
    for t in threads if kind != "conversion" else ():
        internal = {"sales@energotk.ru", "etk2001@mail.ru"}
        incoming = [
            m
            for m in t.message_set.all()
            if m.sender and m.sender.lower() not in internal
        ]
        row = group(t.client)
        row[0] += bool(incoming)
        row[1] += t.is_request
        if not incoming or kind == "funnel":
            continue
        start = min((m.sent_at for m in incoming if m.sent_at), default=None)
        if not start:
            unanswered.append((None, t.pk))
            continue
        reply = min(
            (
                m.sent_at
                for m in t.message_set.all()
                if m.sender.lower() in internal and m.sent_at and m.sent_at >= start
            ),
            default=None,
        )
        if reply:
            times.append(((reply - start).total_seconds() / 60, t.pk))
        else:
            unanswered.append(((now - start).total_seconds() / 60, t.pk))
    coverage = []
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
        row[2] += 1
        row[4] += bool(bill.shipment_confirmed_at)
        parts = list(bill.allocation_set.all())
        amount = sum(p.amount for p in parts)
        if bill.total and amount >= bill.total:
            paid += 1
            row[3] += 1
            covered = None
            if all(p.payment.paid_on for p in parts):
                balance = 0
                for part in sorted(parts, key=lambda p: p.payment.paid_on):
                    balance += part.amount
                    if balance >= bill.total:
                        covered = part.payment.paid_on
                        if bill.issued:
                            delays.append((covered - bill.issued).days)
                        break
            coverage.append((bill, covered))
        elif amount > 0 and bill.total and amount < bill.total:
            partial += 1
    return render(
        request,
        "reports.html",
        dict(
            kind=kind,
            rows=dict(rows),
            totals=[sum(row[i] for row in rows.values()) for i in range(5)],
            coverage=coverage,
            partial_rate=100 * partial / total if total else None,
            unanswered=sorted(
                unanswered,
                key=lambda pair: (pair[0] is not None, pair[0]),
                reverse=True,
            ),
            paid=paid,
            total=total,
            partial=partial,
            rate=100 * paid / total if total else None,
            mean=mean(delays) if delays else None,
            median=median(d for d, _ in times) if times else None,
            worst=sorted(times, reverse=True)[:10],
        ),
    )
