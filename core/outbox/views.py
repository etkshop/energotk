from datetime import timedelta
from email.utils import getaddresses
from html import escape
from math import ceil

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.mailboxes import ADDRESSES
from core.models import MailboxSettings, Message, Snippet, Thread, UIState
from core.rich import clean

from .models import Draft, Upload


class ThreadChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"№{obj.pk} · {obj.latest or 'Без темы'}"


def latest():
    return Message.objects.order_by("-sent_at", "-pk")


class Editor(forms.ModelForm):
    sender = forms.ChoiceField(label="От кого", required=False)

    thread = ThreadChoice(
        label="В ответ на тред",
        required=False,
        empty_label="Новое письмо",
        queryset=Thread.objects.annotate(
            latest=Subquery(
                latest().filter(thread_id=OuterRef("pk")).values("subject")[:1]
            )
        )
        .exclude(latest=None)
        .order_by("-pk"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.reply_id:
            self.initial["thread"] = self.instance.reply.thread_id
        senders = (
            MailboxSettings.objects.filter(protocol="smtp")
            .exclude(encrypted_password="")
            .values_list("mailbox", flat=True)
        )
        self.fields["sender"].choices = [("", "Тестовый файл · без отправки")] + [
            (a, a + " · тест") for a in senders
        ]
        self.order_fields(["sender", "thread", "recipient", "subject", "body"])

    class Meta:
        model = Draft
        fields = ["sender", "recipient", "subject", "body"]
        labels = {"recipient": "Кому", "subject": "Тема", "body": "Текст"}


LIMIT = 10 * 1024 * 1024


def paragraph(text):
    return escape(text).replace("\n", "<br>")


def reply_fields(msg, mode, body):
    own = {*ADDRESSES, settings.DEFAULT_FROM_EMAIL.lower()}
    primary = msg.recipients if msg.is_outgoing else msg.reply_to or msg.sender
    addresses = [primary]
    if mode == "all":
        addresses.extend([msg.recipients, msg.cc])
    recipients = dict.fromkeys(
        a.lower() for _, a in getaddresses(addresses) if a and a.lower() not in own
    )
    subject = ("Fwd: " if mode == "forward" else "Re: ") + msg.subject
    quote = paragraph(f"{msg.sender} · {msg.subject}\n{msg.body}")
    return dict(
        recipient="" if mode == "forward" else ", ".join(recipients),
        subject=subject[:255],
        body=body + f"<blockquote>{quote}</blockquote>",
    )


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def drafts(request):
    if request.method == "GET":
        from core.mail_ui import inbox

        return inbox(request, drafts=True)
    state = UIState.objects.filter(user=request.user).first()
    signature = state.state.get("signature", "") if state else ""
    body = "<p><br></p>" + (f"<p>{paragraph(signature)}</p>" if signature else "")
    if "reply" in request.POST or request.POST.get("thread"):
        if "reply" in request.POST:
            msg = get_object_or_404(Message, pk=request.POST["reply"])
        else:
            thread = get_object_or_404(Thread, pk=request.POST["thread"])
            msg = latest().filter(thread=thread).first()
            if not msg:
                return JsonResponse({"error": "Пустой тред"}, status=400)
        mode = request.POST.get("mode", "reply")
        fields = reply_fields(msg, mode, body)
        if mode == "forward":
            item = Draft.objects.create(**fields)
            parts = list(msg.part_set.all())
            if sum(len(p.data) for p in parts) <= LIMIT:
                Upload.objects.bulk_create(
                    [Upload(draft=item, name=p.name, data=p.data) for p in parts]
                )
            else:
                item.body = (
                    "<p>Вложения превышают 10 МБ и не добавлены.</p>" + item.body
                )
                item.save()
        else:
            item, created = Draft.objects.exclude(status="sent").get_or_create(
                reply=msg, defaults=fields
            )
            if not created and mode == "all" and item.status == "draft":
                targets = dict.fromkeys(
                    x.strip()
                    for x in (item.recipient + "," + fields["recipient"]).split(",")
                    if x.strip()
                )
                item.recipient = ", ".join(targets)
                item.revision += 1
                item.save()
    else:
        item = Draft.objects.create(body=body)
    return redirect("editor", pk=item.pk)


def recipients(value):
    targets = [addr.strip() for addr in value.replace(";", ",").split(",")]
    for addr in targets:
        validate_email(addr)
    return ", ".join(targets)


def state(item):
    seconds = (
        ceil((item.due - timezone.now()).total_seconds())
        if item.status == "queued"
        else 0
    )
    return JsonResponse(
        dict(
            status=item.status,
            label="Сохранено в тестовый файл"
            if item.status == "sent" and item.sender
            else item.get_status_display(),
            uploads=list(item.upload_set.values("id", "name")),
            seconds=max(seconds, 0),
            revision=item.revision,
        )
    )


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def editor(request, pk):
    if request.method == "GET":
        item = get_object_or_404(Draft, pk=pk)
        if "status" in request.GET:
            return state(item)
        return render(
            request,
            "editor.html",
            dict(
                item=item,
                form=Editor(instance=item),
                templates=Snippet.objects.filter(user=request.user).order_by("title"),
            ),
        )
    item = get_object_or_404(Draft.objects.select_for_update(), pk=pk)
    action = request.POST.get("action")
    conflict = JsonResponse(
        {"error": "Письмо уже изменено или срок отмены истёк. Обновите страницу."},
        status=409,
    )
    if request.POST.get("revision") != str(item.revision):
        return conflict
    if action == "cancel":
        if item.status != "queued" or timezone.now() >= item.due:
            return conflict
        item.status, item.due = "draft", None
    elif action in ("send", "save") and item.status == "draft":
        form = Editor(request.POST, instance=item)
        if action == "send":
            form.fields["recipient"] = forms.CharField(
                validators=[recipients], max_length=2000
            )
        if not form.is_valid() or any(c in item.subject for c in "\r\n"):
            return JsonResponse(
                {"error": "Проверьте адрес, тему и текст письма."}, status=400
            )
        item.body = clean(item.body)
        files = request.FILES.getlist("files")
        removed = request.POST.getlist("remove")
        if not all(x.isdecimal() for x in removed):
            return JsonResponse({"error": "Проверьте вложения"}, status=400)
        if (
            sum(x.size for x in files)
            + sum(len(x.data) for x in item.upload_set.exclude(pk__in=removed))
            > LIMIT
        ):
            return JsonResponse({"error": "Общий размер вложений до 10 МБ"}, status=400)
        if "thread" in request.POST:
            thread = form.cleaned_data["thread"]
            if not thread:
                item.reply = None
            elif not item.reply_id or item.reply.thread_id != thread.pk:
                item.reply = latest().select_for_update().filter(thread=thread).first()
                if (
                    not item.reply
                    or Draft.objects.exclude(status="sent")
                    .exclude(pk=item.pk)
                    .filter(reply=item.reply)
                    .exists()
                ):
                    return JsonResponse(
                        {
                            "error": "Для письма уже есть активный ответ. Выберите другой тред."
                        },
                        status=400,
                    )
        if action == "send":
            item.recipient = recipients(item.recipient)
            item.status = "queued"
            item.due = timezone.now() + timedelta(seconds=7)
        item.upload_set.filter(pk__in=removed).delete()
        for file in files:
            Upload.objects.create(draft=item, name=file.name, data=file.read())
    else:
        return conflict
    item.revision += 1
    item.save()
    return state(item)
