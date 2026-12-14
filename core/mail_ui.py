import re
import shlex
from datetime import datetime, timedelta
from html import unescape
from itertools import groupby
from pathlib import Path
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import (
    Count,
    Exists,
    F,
    FilteredRelation,
    OuterRef,
    Prefetch,
    Q,
    Value,
)
from django.db.models.functions import Coalesce, Substr
from django.http import FileResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .business import Resolution, panel, threshold, unpaid
from .mailboxes import ADDRESSES
from .models import (
    Contact,
    Delivery,
    MailFlag,
    Message,
    Part,
    Presence,
    Snippet,
    Thread,
    UIState,
)
from .outbox.models import Draft
from .reports import readers


def quill(request, asset):
    return FileResponse((Path(__file__).parent / "quill" / asset).open("rb"))


@login_required
def part(request, pk):
    obj = get_object_or_404(Part, pk=pk)
    safe = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp"}
    preview = request.GET.get("preview") and obj.mime in safe
    from io import BytesIO

    response = FileResponse(
        BytesIO(bytes(obj.data)),
        filename=obj.name,
        as_attachment=not preview,
        content_type=obj.mime if preview else "application/octet-stream",
    )
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'self'"
    return response


@login_required
def options(request):
    snippets = Snippet.objects.filter(user=request.user)
    state, _ = UIState.objects.select_for_update().get_or_create(user=request.user)
    if request.method == "POST":
        data = request.POST
        if "signature" in data:
            state.state["signature"] = data["signature"]
            state.save()
        else:
            obj = (
                get_object_or_404(snippets, pk=data["id"])
                if data.get("id")
                else Snippet(user=request.user)
            )
            if data.get("delete") and obj.pk:
                obj.delete()
            elif data.get("text") and 0 < len(data.get("title", "")) <= 120:
                obj.title, obj.text = data["title"], data["text"]
                obj.save()
            else:
                return HttpResponseBadRequest()
        return redirect("/mail/settings/")
    from .mailboxes import mail_forms
    from .preferences import options as business_options

    return render(
        request,
        "mail_settings.html",
        dict(
            business_form=business_options(request, embedded=True),
            snippets=snippets,
            signature=state.state.get("signature", ""),
            servers=mail_forms(),
        ),
    )


@login_required
@require_POST
def flag(request, pk):
    msg = get_object_or_404(Message, pk=pk)
    mark, _ = MailFlag.objects.select_for_update().get_or_create(
        user=request.user, message=msg
    )
    action = request.POST.get("action")
    if action == "star":
        mark.star = not mark.star
    elif action in ("read", "unread"):
        mark.unread = action == "unread"
    elif action in ("archive", "trash", "spam", "restore"):
        mark.location = "" if action == "restore" else action
    else:
        return HttpResponseBadRequest()
    mark.save()
    return redirect("/?" + request.GET.urlencode())


def search(rows, value):
    try:
        words = shlex.split(value)
    except ValueError:
        words = value.split()
    for word in words:
        key, _, term = word.partition(":")
        if key.lower() not in ("от", "кому", "тема", "дата") or not _:
            key, term = "", word
        key = key.lower()
        pred = Q()
        if key in ("", "от"):
            pred |= Q(sender__icontains=term)
        if key in ("", "кому"):
            pred |= Q(recipients__icontains=term) | Q(cc__icontains=term)
        if key in ("", "тема"):
            pred |= Q(subject__icontains=term)
        if not key:
            pred |= Q(body__icontains=term)
        if key in ("", "дата"):
            for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
                try:
                    pred |= Q(sent_at__date=datetime.strptime(term, fmt).date())
                    break
                except ValueError:
                    continue
        if not pred:
            return rows.none()
        rows = rows.filter(pred)
    return rows


def group(msg, today):
    if not msg.sent_at:
        return "Ранее"
    day = timezone.localdate(msg.sent_at)
    if day == today:
        return "Сегодня"
    if day == today - timedelta(days=1):
        return "Вчера"
    return (
        "На этой неделе"
        if today - timedelta(days=today.weekday()) <= day < today
        else "Ранее"
    )


def body_blocks(text):
    blocks = []
    for quote, lines in groupby(text.splitlines(), lambda line: line.startswith(">")):
        if quote:
            lines = [line.lstrip(">").lstrip() for line in lines]
            lines = [
                line
                for line in lines
                if not re.fullmatch(r"(?:-{3,}|.*\bпис?шет:)\s*", line, re.I)
            ]
        else:
            lines = list(lines)
        if lines:
            blocks.append((quote, len(lines) > 8, "\n".join(lines)))
    return blocks


@login_required
def inbox(request, pk=None, letter=None, drafts=False):
    user = request.user
    partial = request.GET.get("sidebar")
    folder = request.GET.get("folder", "")
    section = request.GET.get("q", "all" if folder else "inbox")
    if drafts:
        section = "drafts"
    term = request.GET.get("s", "").strip()
    selected = get_object_or_404(Message, pk=letter) if letter else None
    current = (
        get_object_or_404(Thread, pk=pk)
        if pk
        else (selected.thread if selected else None)
    )
    messages = []
    if current and not partial:
        Presence.objects.update_or_create(
            thread=current, user=user, defaults={"seen": timezone.now()}
        )
        messages = list(
            (Message.objects.filter(pk=letter) if letter else current.message_set.all())
            .prefetch_related(Prefetch("part_set", queryset=Part.objects.defer("data")))
            .order_by("sent_at", "pk")
        )
        names = dict(
            Contact.objects.filter(
                email__in=[
                    m.sender.lower() for m in messages if not m.sender_name and m.sender
                ]
            ).values_list("email", "name")
        )
        for msg in messages:
            msg.display_name = msg.sender_name or names.get(msg.sender.lower())
            text = msg.body
            if msg.rich and "&gt;" in msg.rich and not re.search(r"(?m)^>", text):
                # HTML-only mail can use BR instead of literal line breaks.
                lines = re.sub(r"<br>|</(?:p|li|pre)>", "\n", msg.rich)
                text = unescape(re.sub(r"<[^>]+>", "", lines))
            if not msg.rich or re.search(r"(?m)^>", text):
                msg.blocks = body_blocks(text)
            mark, _ = MailFlag.objects.get_or_create(user=user, message=msg)
            if mark.unread is not False:
                mark.unread = False
                mark.save()
            msg.mark = mark
    rows = Message.objects.annotate(
        mark=FilteredRelation("mailflag", condition=Q(mailflag__user=user)),
        star=Coalesce("mark__star", Value(False)),
        location=Coalesce("mark__location", Value("")),
        personal=F("mark__unread"),
        remote=Exists(Delivery.objects.filter(message=OuterRef("pk"), unread=True)),
        copied=Exists(Delivery.objects.filter(message=OuterRef("pk"))),
        preview=Substr("body", 1, 80),
        attached=Exists(Part.objects.filter(message=OuterRef("pk"))),
    ).defer("rich", "body")
    folders = {}
    tree = {}
    totals = (
        rows.filter(delivery__isnull=False)
        .values("delivery__folder")
        .annotate(
            total=Count(
                "pk",
                filter=Q(personal=True)
                | Q(personal__isnull=True, delivery__unread=True),
                distinct=True,
            )
        )
        .order_by("delivery__folder")
    )
    for record in totals:
        name = record["delivery__folder"]
        folders[name] = record["total"]
        node = tree
        for segment in name.split("/"):
            entry = node.setdefault(segment, {"children": {}})
            node = entry["children"]
        entry.update(name=name, count=folders[name])
    boxes = {
        "inbox": "Входящие",
        "sent": "Отправленные",
        "all": "Все письма",
        "archive": "Архив",
        "spam": "Спам",
        "trash": "Корзина",
    }
    if section in ("archive", "spam", "trash"):
        rows = rows.filter(location=section)
    else:
        rows = rows.exclude(location__in=["spam", "trash"])
        if section == "sent":
            rows = rows.filter(is_outgoing=True)
        elif section != "all":
            rows = rows.filter(is_outgoing=False).exclude(location="archive")
    if folder:
        rows = rows.filter(Q(folder=folder) | Q(delivery__folder=folder)).distinct()
    items = Draft.objects.filter(status="draft").order_by("-pk")
    if drafts:
        rows = rows.none()
        if term:
            items = items.filter(
                Q(subject__icontains=term)
                | Q(body__icontains=term)
                | Q(recipient__icontains=term)
            )
    rows = search(rows, term).order_by(
        F("star").desc(nulls_last=True), F("sent_at").desc(nulls_last=True), "-pk"
    )
    page = Paginator(rows, 100).get_page(request.GET.get("page"))
    rows = page.object_list
    today = timezone.localdate()
    for msg in rows:
        msg.show_recipient = msg.is_outgoing or msg.sender.lower() in ADDRESSES
        msg.group = ("★ " if msg.star else "") + group(msg, today)
        msg.unread = (
            msg.personal
            if msg.personal is not None
            else (msg.remote if msg.copied else not msg.is_outgoing)
        )
    base = urlencode(dict(q=section, s=term, folder=folder))
    query = base + "&page=" + str(page.number)
    return render(
        request,
        "mail_refresh.html" if partial else "mail_home.html",
        dict(
            **(panel(current, selected) if not partial else {}),
            resolution=Resolution(),
            overdue=unpaid(user).count(),
            days=threshold(user),
            rows=rows,
            base=base,
            page=page,
            boxes=boxes,
            items=items,
            pending=Draft.objects.filter(status__in=["queued", "sending", "unknown"]),
            title="Черновики" if drafts else folder or boxes.get(section),
            section=section,
            term=term,
            folder=folder,
            folders=folders,
            tree=tree,
            query=query,
            current=current,
            letter=letter,
            messages=messages,
            readers=readers(current, user) if messages else [],
            draft_count=Draft.objects.filter(status="draft").count(),
        ),
    )
