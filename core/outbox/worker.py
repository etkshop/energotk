from email.utils import make_msgid
from html import unescape

from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.filebased import EmailBackend
from django.db import transaction
from django.utils import timezone
from django.utils.html import strip_tags

from core.mail import ingest

from .models import Draft


def deliver_one():
    # Commit the claim before I/O. Never automatically replay an ambiguous delivery.
    with transaction.atomic():
        item = (
            Draft.objects.select_for_update(skip_locked=True)
            .filter(status="queued", due__lte=timezone.now())
            .order_by("due")
            .first()
        )
        if not item:
            return False
        item.status = "sending"
        item.save(update_fields=["status"])
    result = "unknown"
    try:
        headers = {
            "Message-ID": make_msgid(
                domain=item.sender.partition("@")[2] or "example.test"
            )
        }
        if item.reply_id and item.reply.message_id:
            headers["In-Reply-To"] = "<" + item.reply.message_id.strip("<>") + ">"
        message = EmailMultiAlternatives(
            item.subject,
            unescape(strip_tags(item.body.replace("<br>", "\n").replace("</p>", "\n"))),
            from_email=item.sender or None,
            to=item.recipient.split(", "),
            headers=headers,
            connection=EmailBackend(),
        )
        message.attach_alternative(item.body, "text/html")
        for upload in item.upload_set.all():
            message.attach(upload.name, bytes(upload.data))
        if message.send() == 1:
            result = "sent"
            if item.sender or item.reply_id or item.upload_set.exists():
                copy = ingest(message.message().as_bytes(), outgoing=True)
                copy.folder = "Тестовая отправка"
                copy.save(update_fields=["folder"])
    except Exception:
        # Even a disconnect after acceptance must not trigger a retry.
        pass
    Draft.objects.filter(pk=item.pk, status="sending").update(status=result)
    return True
