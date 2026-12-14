from datetime import timedelta

from django.contrib.auth.models import User
from django.db import models as m
from django.utils import timezone


class Client(m.Model):
    domain = m.CharField(max_length=253, null=True, unique=True)
    kpp = m.TextField(blank=True)
    ogrn = m.TextField(blank=True)
    address = m.TextField(blank=True)
    status = m.TextField(blank=True)
    registry = m.JSONField(default=dict, blank=True)
    fetched_at = m.DateTimeField(null=True)
    name = m.TextField()
    inn = m.CharField(max_length=12, blank=True)
    region = m.TextField(blank=True)
    manager = m.ForeignKey(User, m.PROTECT, null=True)


class Thread(m.Model):
    is_request = m.BooleanField(default=False)
    assistant = m.JSONField(default=dict, blank=True)
    carrier = m.BooleanField(default=False)
    client = m.ForeignKey(Client, m.PROTECT, null=True)


class Message(m.Model):
    review_inns = m.JSONField(default=list, blank=True)
    manual_client = m.ForeignKey(Client, m.PROTECT, null=True)
    imported_at = m.DateTimeField(default=timezone.now, editable=False)
    mime_loaded = m.BooleanField(default=False)
    recipients = m.TextField(blank=True)
    cc = m.TextField(blank=True)
    reply_to = m.TextField(blank=True)
    rich = m.TextField(blank=True)
    folder = m.CharField(max_length=1024, blank=True)
    is_outgoing = m.BooleanField(default=False)
    conflict = m.BooleanField(default=False)
    thread = m.ForeignKey(Thread, m.PROTECT)
    message_id = m.TextField(blank=True)
    digest = m.CharField(max_length=64, unique=True)
    subject = m.TextField(blank=True)
    sender = m.EmailField(blank=True)
    sender_name = m.TextField(blank=True)
    body = m.TextField(blank=True)
    sent_at = m.DateTimeField(null=True)


class Invoice(m.Model):
    @classmethod
    def current(cls):
        active = cls.objects.filter(active_version=True)
        active = active.exclude(
            pk__in=active.filter(replaces__isnull=False).values("replaces")
        )
        # Unresolved PDF versions must not be counted as separate debts.
        same = active.filter(
            number=m.OuterRef("number"),
            issued=m.OuterRef("issued"),
            document__kind="invoice",
        ).exclude(pk=m.OuterRef("pk"))
        has_pdf = Document.objects.filter(invoice=m.OuterRef("pk"), kind="invoice")
        return active.exclude(m.Exists(has_pdf) & m.Exists(same))

    active_version = m.BooleanField(default=True)
    buyer = m.TextField(blank=True)
    buyer_inn = m.CharField(max_length=12, blank=True)
    client = m.ForeignKey(Client, m.PROTECT, null=True)
    thread = m.ForeignKey(Thread, m.PROTECT, null=True)
    replaces = m.ForeignKey("self", m.PROTECT, null=True)
    number = m.TextField()
    issued = m.DateField(null=True)
    total = m.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    vat = m.DecimalField(max_digits=18, decimal_places=2, null=True)
    shipment_confirmed_at = m.DateTimeField(null=True)


class Document(m.Model):
    chosen = m.BooleanField(default=False)
    invoice = m.ForeignKey(Invoice, m.PROTECT)
    source = m.ForeignKey(Message, m.PROTECT, null=True)
    filename = m.TextField(blank=True)
    ocr = m.BooleanField(default=False)
    kind = m.CharField(max_length=10, choices={"invoice": "Счёт", "upd": "УПД"})
    version = m.PositiveIntegerField()
    digest = m.CharField(max_length=64, unique=True)
    pdf = m.FileField(upload_to="documents")

    class Meta:
        unique_together = ("invoice", "kind", "version")


class Payment(m.Model):
    bank_key = m.TextField(unique=True)
    paid_on = m.DateField(null=True)
    payer_inn = m.CharField(max_length=12, blank=True)
    purpose = m.TextField(blank=True)
    amount = m.DecimalField(max_digits=18, decimal_places=2)
    invoices = m.ManyToManyField(Invoice, through="Allocation")


class Allocation(m.Model):
    invoice = m.ForeignKey(Invoice, m.PROTECT)
    payment = m.ForeignKey(Payment, m.PROTECT)
    amount = m.DecimalField(max_digits=18, decimal_places=2)
    reason = m.TextField()
    confirmed_by = m.ForeignKey(User, m.PROTECT, null=True)

    class Meta:
        constraints = [
            m.CheckConstraint(condition=m.Q(amount__gt=0), name="positive_allocation")
        ]


class Reminder(m.Model):
    user = m.ForeignKey(User, m.PROTECT)
    message = m.ForeignKey(Message, m.PROTECT)
    due = m.DateTimeField()


class UIState(m.Model):
    user = m.OneToOneField(User, m.CASCADE)
    state = m.JSONField(default=dict)


class Action(m.Model):
    actor = m.ForeignKey(User, m.PROTECT, null=True)
    created = m.DateTimeField(auto_now_add=True)
    entity = m.TextField()
    object_id = m.BigIntegerField()
    operation = m.TextField()


class Job(m.Model):
    kind = m.TextField()
    payload = m.JSONField(default=dict)
    status = m.TextField(default="pending", db_index=True)


class ThreadKey(m.Model):
    identifier = m.TextField(unique=True)
    thread = m.ForeignKey(Thread, m.CASCADE)


class Delivery(m.Model):
    unread = m.BooleanField(default=False)
    message = m.ForeignKey(Message, m.CASCADE)
    mailbox = m.TextField()
    folder = m.TextField()
    uidvalidity = m.PositiveBigIntegerField()
    uid = m.PositiveBigIntegerField()

    class Meta:
        unique_together = ("mailbox", "folder", "uidvalidity", "uid", "message")


class RegionAssignment(m.Model):
    user = m.ForeignKey(User, m.CASCADE)
    region = m.TextField()

    class Meta:
        unique_together = ("user", "region")


class MergeRequest(m.Model):
    left = m.ForeignKey(Thread, m.CASCADE, related_name="left_requests")
    right = m.ForeignKey(Thread, m.CASCADE, related_name="right_requests")

    class Meta:
        unique_together = ("left", "right")


class InvoiceItem(m.Model):
    invoice = m.ForeignKey(Invoice, m.CASCADE)
    sku = m.TextField()
    name = m.TextField()
    quantity = m.DecimalField(max_digits=18, decimal_places=4)
    price = m.DecimalField(max_digits=18, decimal_places=2)


class ThreadMark(m.Model):
    user = m.ForeignKey(User, m.CASCADE)
    thread = m.ForeignKey(Thread, m.CASCADE)
    waiting = m.BooleanField(default=False)
    done = m.BooleanField(default=False)

    class Meta:
        unique_together = ("user", "thread")


class Candidate(m.Model):
    document = m.ForeignKey(Document, m.CASCADE)
    message = m.ForeignKey(Message, m.CASCADE)

    class Meta:
        unique_together = ("document", "message")


class Preferences(m.Model):
    data = m.JSONField(default=dict)


class Presence(m.Model):
    thread = m.ForeignKey(Thread, m.CASCADE)
    user = m.ForeignKey(User, m.CASCADE)
    seen = m.DateTimeField()

    class Meta:
        unique_together = ("thread", "user")


def initial_date():
    return timezone.localdate() - timedelta(days=14)


def initial_folders():
    return ["INBOX", "Sent"]


class MailboxSettings(m.Model):
    sync_from_date = m.DateField(default=initial_date, null=True, blank=True)
    available_folders = m.JSONField(default=list)
    sync_folders = m.JSONField(default=initial_folders)
    sent_folder = m.TextField(default="Sent")
    mailbox = m.EmailField()
    protocol = m.CharField(max_length=4, choices={"imap": "IMAP", "smtp": "SMTP"})
    host = m.CharField(max_length=253)
    port = m.PositiveIntegerField()
    login = m.CharField(max_length=254)
    encrypted_password = m.TextField(editable=False)
    ssl = m.BooleanField(default=True)
    revision = m.PositiveIntegerField(default=0)
    last_sync = m.DateTimeField(null=True)
    status = m.TextField(blank=True)

    class Meta:
        unique_together = ("mailbox", "protocol")


class MailFlag(m.Model):
    user = m.ForeignKey(User, m.CASCADE)
    message = m.ForeignKey(Message, m.CASCADE)
    unread = m.BooleanField(null=True)
    star = m.BooleanField(default=False)
    location = m.CharField(max_length=10, blank=True)

    class Meta:
        unique_together = ("user", "message")


class Part(m.Model):
    message = m.ForeignKey(Message, m.CASCADE)
    name = m.TextField()
    mime = m.TextField()
    data = m.BinaryField()


class Snippet(m.Model):
    user = m.ForeignKey(User, m.CASCADE)
    title = m.CharField(max_length=120)
    text = m.TextField()


class Contact(m.Model):
    client = m.ForeignKey(Client, m.CASCADE, related_name="contacts")
    email = m.EmailField(unique=True)
    name = m.CharField(max_length=200, blank=True)
    phone = m.CharField(max_length=80, blank=True)
    position = m.CharField(max_length=200, blank=True)
