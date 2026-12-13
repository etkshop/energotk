from django.core.mail import EmailMessage
from django.core.mail.backends.filebased import EmailBackend
from django.db import transaction
from django.utils import timezone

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
        headers = {}
        if item.reply_id and item.reply.message_id:
            headers["In-Reply-To"] = "<" + item.reply.message_id.strip("<>") + ">"
        message = EmailMessage(
            item.subject,
            item.body,
            to=[item.recipient],
            headers=headers,
            connection=EmailBackend(),
        )
        message.content_subtype = "markdown"
        if message.send() == 1:
            result = "sent"
    except Exception:
        # Even a disconnect after acceptance must not trigger a retry.
        result = "unknown"
    Draft.objects.filter(pk=item.pk, status="sending").update(status=result)
    return True
