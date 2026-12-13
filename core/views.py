from importlib.resources import files

from django.contrib.auth.decorators import login_required
from django.contrib.postgres.aggregates import BoolOr
from django.db import connection, transaction
from django.db.models import Count, F, OuterRef, Q
from django.http import FileResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .mail import merge_threads
from .models import Delivery, MailboxSettings, MergeRequest, Message, Thread
from .queues import dashboard
from .reports import Presence, readers


def htmx(request):
    asset = files("django_htmx").joinpath("static/django_htmx/htmx.min.js")
    return FileResponse(asset.open("rb"), content_type="text/javascript")


@login_required
def inbox(request, pk=None):
    order = F("sent_at").desc(nulls_last=True)
    latest = Message.objects.filter(thread_id=OuterRef("pk")).order_by(order, "-id")
    threads = (
        Thread.objects.annotate(
            size=Count("message"),
            warning=BoolOr("message__conflict"),
            subject=latest.values("subject")[:1],
            sender=latest.values("sender")[:1],
            last=latest.values("sent_at")[:1],
        )
        .filter(size__gt=0)
        .order_by(F("last").desc(nulls_last=True), "-id")
    )
    folder = request.GET.get("folder", "")
    folders = {
        name: 0
        for names in MailboxSettings.objects.filter(protocol="imap").values_list(
            "sync_folders", flat=True
        )
        for name in names
    }
    folders.update(
        Delivery.objects.values("folder")
        .annotate(n=Count("pk", filter=Q(unread=True)))
        .values_list("folder", "n")
    )
    if folder:
        threads = threads.filter(
            pk__in=Message.objects.filter(
                Q(delivery__folder=folder) | Q(folder=folder)
            ).values("thread_id")
        )
    current = get_object_or_404(Thread, pk=pk) if pk else None
    partial = request.GET.get("sidebar") == "1"
    if current and not partial:
        Presence.objects.update_or_create(
            thread=current, user=request.user, defaults={"seen": timezone.now()}
        )
    messages = current.message_set.order_by("sent_at", "id") if current else []
    return render(
        request,
        "sidebar.html" if partial else "inbox.html",
        dict(
            folder=folder,
            folders=folders,
            merges=MergeRequest.objects.all(),
            **dashboard(request.user, threads, request.GET.get("q", "inbox")),
            messages=messages,
            current=current,
            readers=readers(current, request.user) if current and not partial else [],
        ),
    )


@login_required
@require_POST
@transaction.atomic
def confirm(request, pk):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(11001)")
    pair = get_object_or_404(MergeRequest, pk=pk)
    candidates = (pair.left, pair.right)
    for keep in candidates:
        if str(keep.pk) == request.POST.get("keep") and (
            keep.client_id or not any(t.client_id for t in candidates)
        ):
            merge_threads(keep.pk, {pair.left_id, pair.right_id} - {keep.pk})
            return redirect("thread", pk=keep.pk)
    return HttpResponseBadRequest()
