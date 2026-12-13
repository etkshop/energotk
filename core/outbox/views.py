from datetime import timedelta
from math import ceil

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.models import Message
from core.preferences import templates

from .models import Draft


class Editor(forms.ModelForm):
    class Meta:
        model = Draft
        fields = ["recipient", "subject", "body"]
        labels = {"recipient": "Кому", "subject": "Тема", "body": "Тело (Markdown)"}


@login_required
@require_http_methods(["GET", "POST"])
def drafts(request):
    if request.method == "GET":
        return render(request, "drafts.html", {"items": Draft.objects.order_by("-pk")})
    if "reply" in request.POST:
        msg = get_object_or_404(Message, pk=request.POST["reply"])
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
        if action == "send":
            item.status = "queued"
            item.due = timezone.now() + timedelta(seconds=7)
    else:
        return conflict
    item.revision += 1
    item.save()
    return state(item)
