from datetime import timedelta
from math import ceil

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.models import Message, Thread
from core.preferences import templates

from .models import Draft


class ThreadChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"№{obj.pk} · {obj.latest or 'Без темы'}"


def latest():
    return Message.objects.order_by("-sent_at", "-pk")


class Editor(forms.ModelForm):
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
        self.order_fields(["thread", "recipient", "subject", "body"])

    class Meta:
        model = Draft
        fields = ["recipient", "subject", "body"]
        labels = {"recipient": "Кому", "subject": "Тема", "body": "Тело (Markdown)"}


@login_required
@require_http_methods(["GET", "POST"])
def drafts(request):
    if request.method == "GET":
        return render(request, "drafts.html", {"items": Draft.objects.order_by("-pk")})
    if "reply" in request.POST or request.POST.get("thread"):
        if "reply" in request.POST:
            msg = get_object_or_404(Message, pk=request.POST["reply"])
        else:
            thread = get_object_or_404(Thread, pk=request.POST["thread"])
            msg = latest().filter(thread=thread).first()
            if not msg:
                return JsonResponse({"error": "Пустой тред"}, status=400)
        item, _ = Draft.objects.exclude(status="sent").get_or_create(
            reply=msg,
            defaults={"recipient": msg.sender, "subject": ("Re: " + msg.subject)[:255]},
        )
    else:
        item = Draft.objects.create()
    return redirect("editor", pk=item.pk)


def state(item):
    seconds = (
        ceil((item.due - timezone.now()).total_seconds())
        if item.status == "queued"
        else 0
    )
    return JsonResponse(
        dict(
            status=item.status,
            label=item.get_status_display(),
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
            dict(item=item, form=Editor(instance=item), templates=templates(item)),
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
            form.fields["recipient"] = forms.EmailField()
        if not form.is_valid() or any(c in item.subject for c in "\r\n"):
            return JsonResponse(
                {"error": "Проверьте адрес, тему и текст письма."}, status=400
            )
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
            item.status = "queued"
            item.due = timezone.now() + timedelta(seconds=7)
    else:
        return conflict
    item.revision += 1
    item.save()
    return state(item)
