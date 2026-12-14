import re
from datetime import UTC
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from hashlib import sha256
from html.parser import HTMLParser

from django.db import connection, transaction

from .models import Delivery, MergeRequest, Message, Part, Thread, ThreadKey, ThreadMark
from .rich import clean


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if not self.cdata_elem:
            self.parts.append(data)


def identifiers(value):
    return re.findall(r"<[^<>\s]+>", value)


def fingerprint(mail, mid):
    # Exclude delivery headers and MIME transfer encoding, keep attachment bytes.
    digest = sha256()

    def add(data):
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)

    add(mid.encode())
    for name in ("From", "To", "Cc", "Date", "Subject"):
        add(str(mail.get(name, "")).encode())
    for part in mail.walk():
        if not part.is_multipart():
            add(part.get_content_type().encode())
            add((part.get_filename() or "").encode())
            data = part.get_payload(decode=True) or b""
            if part.get_content_maintype() == "text":
                data = data.replace(b"\r\n", b"\n")
            add(data)
    return digest.hexdigest()


def addresses(mail, name):
    # RFC 2047 §6.2: ignore folding whitespace between adjacent encoded words.
    values = []
    for key, raw in mail.raw_items():
        if key.lower() == name.lower():
            joined = re.sub(r"(?<=\?=)[ \t\r\n]+(?==\?[^?\s]+\?[bBqQ]\?)", "", raw)
            values.append(str(mail.policy.header_fetch_parse(key, joined)))
    return ", ".join(values)


@transaction.atomic
def ingest(raw, delivery=None, *, outgoing=False):
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    mid = next(iter(identifiers(mail.get("Message-ID", ""))), "")
    keys = {mid} if mid else set()
    for header in ("References", "In-Reply-To"):
        for value in mail.get_all(header, []):
            keys.update(identifiers(value))
    part = mail.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
    if part and not part.get_content_charset() and "\ufffd" in body:
        body = (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
    if part and part.get_content_type() == "text/html":
        parser = Text()
        parser.feed(body)
        body = " ".join(parser.parts)
    date = getattr(mail.get("Date"), "datetime", None)
    if date and not date.tzinfo:
        date = date.replace(tzinfo=UTC)
    sender_name, sender = parseaddr(addresses(mail, "From"))
    fields = dict(
        mime_loaded=True,
        recipients=addresses(mail, "To"),
        cc=addresses(mail, "Cc"),
        reply_to=parseaddr(str(mail.get("Reply-To", "")))[1],
        rich=clean(html.get_content()) if (html := mail.get_body(("html",))) else "",
        folder=delivery[1] if delivery else "",
        is_outgoing=outgoing,
        subject=str(mail.get("Subject", "")),
        sent_at=date,
        body=body,
        sender=sender,
        sender_name=sender_name,
    )
    msg = persist(mid, keys, fingerprint(mail, mid), delivery, fields)
    if sender_name and not msg.sender_name:
        msg.sender_name = sender_name
        msg.save(update_fields=["sender_name"])
    if not msg.mime_loaded:
        for field in ("recipients", "cc", "reply_to", "rich", "mime_loaded"):
            setattr(msg, field, fields[field])
        msg.save()
    if mail.is_multipart() and not msg.part_set.exists():
        for attachment in mail.walk():
            if attachment.is_multipart() or not (
                attachment.get_filename()
                or attachment.get_content_disposition() == "attachment"
                or attachment.get_content_maintype() == "image"
            ):
                continue
            Part.objects.create(
                message=msg,
                name=attachment.get_filename() or "attachment",
                mime=attachment.get_content_type(),
                data=attachment.get_payload(decode=True) or b"",
            )
    from .business import remember

    remember(msg, sender_name)
    return msg


@transaction.atomic
def persist(mid, keys, digest, delivery, fields):
    # Serialize graph changes across concurrent local imports.
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(11001)")
    msg = Message.objects.filter(digest=digest).first()
    duplicates = (
        Message.objects.filter(message_id=mid) if mid else Message.objects.none()
    )
    if delivery:
        mailbox, folder, validity, uid = delivery
        if msg and (not msg.folder or (fields["is_outgoing"] and not msg.is_outgoing)):
            msg.folder = folder
            msg.is_outgoing = fields["is_outgoing"]
            msg.save(update_fields=["folder", "is_outgoing"])
        source = dict(mailbox=mailbox, folder=folder, uidvalidity=validity, uid=uid)
        duplicates |= Message.objects.filter(
            pk__in=Delivery.objects.filter(**source).values("message")
        )
    collisions = duplicates.exclude(digest=digest)
    if collisions.exists() or (msg and msg.conflict):
        collisions.filter(conflict=False).update(conflict=True)
        if not msg:
            msg = Message.objects.create(
                message_id=mid,
                digest=digest,
                thread=Thread.objects.create(),
                conflict=True,
                **fields,
            )
        elif not msg.conflict:
            msg.conflict = True
            msg.save(update_fields=["conflict"])
        if delivery:
            Delivery.objects.get_or_create(message=msg, **source)
        return msg
    known = dict(
        ThreadKey.objects.filter(identifier__in=keys).values_list(
            "identifier", "thread_id"
        )
    )
    ids = set(known.values())
    if msg:
        ids.add(msg.thread_id)
    thread_id = (
        msg.thread_id
        if msg
        else known.get(mid) or (min(ids) if ids else Thread.objects.create().pk)
    )
    others = ids - {thread_id}
    if others:
        if (
            Thread.objects.filter(pk__in=ids, client__isnull=False).exists()
            or Thread.objects.filter(pk__in=ids, invoice__isnull=False).exists()
        ):
            for other in others:
                left, right = sorted((thread_id, other))
                MergeRequest.objects.get_or_create(left_id=left, right_id=right)
        else:
            merge_threads(thread_id, others)
    ThreadKey.objects.bulk_create(
        [ThreadKey(identifier=k, thread_id=thread_id) for k in keys - known.keys()]
    )
    if not msg:
        msg = Message.objects.create(
            message_id=mid, digest=digest, thread_id=thread_id, **fields
        )
        if (
            not msg.is_outgoing
            and msg.sender
            and msg.sender.lower()
            not in {
                "sales@energotk.ru",
                "etk2001@mail.ru",
            }
        ):
            previous = Message.objects.filter(thread_id=thread_id).exclude(pk=msg.pk)
            if (
                not msg.sent_at
                or not previous.filter(sent_at__gte=msg.sent_at).exists()
            ):
                ThreadMark.objects.filter(thread_id=thread_id).update(
                    done=False, waiting=False
                )
    else:
        msg.thread_id = thread_id
    if delivery:
        Delivery.objects.get_or_create(message=msg, **source)
    return msg


def merge_threads(target, others):
    from django.db.models import Q

    from .models import Invoice

    for pair in MergeRequest.objects.filter(
        Q(left_id__in=others) | Q(right_id__in=others)
    ):
        for other in {pair.left_id, pair.right_id} - others - {target}:
            left, right = sorted((target, other))
            MergeRequest.objects.get_or_create(left_id=left, right_id=right)
    if Thread.objects.filter(pk__in=others, is_request=True).exists():
        Thread.objects.filter(pk=target).update(is_request=True)
    Invoice.objects.filter(thread_id__in=others).update(thread_id=target)
    Message.objects.filter(thread_id__in=others).update(thread_id=target)
    ThreadKey.objects.filter(thread_id__in=others).update(thread_id=target)
    Thread.objects.filter(pk__in=others).delete()
