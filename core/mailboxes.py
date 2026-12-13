import base64
import hashlib
import imaplib
import ipaddress
import re
import smtplib
import socket
import ssl
from contextlib import contextmanager

from cryptography.fernet import Fernet, InvalidToken
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.timesince import timesince
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .mail import ingest
from .models import Delivery, Job, MailboxSettings

ADDRESSES = ("sales@energotk.ru", "etk2001@mail.ru")
PORTS = {"imap": 993, "smtp": 465}


def cipher():
    key = hashlib.sha256(
        b"barabachka/mail/v1\0" + settings.SECRET_KEY.encode()
    ).digest()
    return Fernet(base64.urlsafe_b64encode(key))


class Server(forms.Form):
    host = forms.RegexField(r"^[A-Za-z0-9.-]+$", label="Сервер", max_length=253)
    port = forms.IntegerField(label="Порт", min_value=1, max_value=65535)
    login = forms.RegexField(r"^[^\s\x00]+$", label="Логин", max_length=254)
    password = forms.CharField(
        label="Пароль",
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    ssl = forms.BooleanField(label="Использовать SSL/TLS", required=False, initial=True)


def mail_forms():
    configs = {(c.mailbox, c.protocol): c for c in MailboxSettings.objects.all()}
    for index, address in enumerate(ADDRESSES):
        forms_list = []
        for protocol, port in PORTS.items():
            obj = configs.get((address, protocol))
            initial = (
                {k: getattr(obj, k) for k in ("host", "port", "login", "ssl")}
                if obj
                else dict(port=port, login=address)
            )
            form = Server(initial=initial, auto_id=f"{protocol}{index}_%s")
            if obj:
                form.fields["password"].widget.attrs["placeholder"] = "••••••••"
            forms_list.append((protocol, form, obj))
        yield index, address, forms_list


def check_host(host):
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(a[4][0]).is_global for a in addresses
    ):
        raise ValueError


@contextmanager
def connection(obj):
    check_host(obj.host)
    ctx = ssl.create_default_context()
    imap = obj.protocol == "imap"
    if imap:
        client = (
            imaplib.IMAP4_SSL(obj.host, obj.port, ssl_context=ctx, timeout=12)
            if obj.ssl
            else imaplib.IMAP4(obj.host, obj.port, timeout=12)
        )
    else:
        client = (
            smtplib.SMTP_SSL(obj.host, obj.port, context=ctx, timeout=12)
            if obj.ssl
            else smtplib.SMTP(obj.host, obj.port, timeout=12)
        )
    with client:
        if not obj.ssl:
            if imap:
                client.starttls(ctx)
            else:
                client.starttls(context=ctx)
        password = cipher().decrypt(obj.encrypted_password.encode()).decode()
        try:
            client.login(obj.login, password)
        except (smtplib.SMTPAuthenticationError, imaplib.IMAP4.error) as exc:
            raise PermissionError from exc
        yield client


def failure(error):
    if isinstance(error, PermissionError):
        return "Ошибка: неверный логин или пароль"
    if isinstance(error, InvalidToken):
        return "Ошибка: введите пароль заново"
    return "Ошибка подключения. Проверьте сервер, порт и настройки TLS."


@sensitive_post_parameters("password")
@login_required
@require_http_methods(["GET", "POST"])
def configure(request, index, protocol):
    if index >= len(ADDRESSES) or protocol not in PORTS:
        raise Http404
    key = dict(mailbox=ADDRESSES[index], protocol=protocol)
    if request.method == "GET":
        obj = MailboxSettings.objects.filter(**key).first()
        if not obj:
            raise Http404
        return JsonResponse(
            dict(
                message=obj.status,
                ok=not obj.status.startswith("Ошибка"),
                running=obj.status in ("В очереди", "Синхронизация…"),
                last=timesince(obj.last_sync) + " назад"
                if obj.last_sync
                else "ещё не выполнялась",
            )
        )
    form = Server(request.POST)
    if not form.is_valid():
        return JsonResponse(dict(ok=False, message="Проверьте сервер, порт и логин."))
    values = form.cleaned_data
    secret = values.pop("password")
    checking = "check" in request.POST
    query = MailboxSettings.objects
    obj = (query if checking else query.select_for_update()).filter(
        **key
    ).first() or MailboxSettings(**key)
    if secret:
        obj.encrypted_password = cipher().encrypt(secret.encode()).decode()
    elif not obj.pk or any(getattr(obj, k) != v for k, v in values.items()):
        return JsonResponse(dict(ok=False, message="Введите пароль для этих настроек."))
    if obj.host != values["host"] or obj.login != values["login"]:
        obj.last_sync = None
    for name, value in values.items():
        setattr(obj, name, value)
    if checking:
        try:
            with connection(obj):
                pass
        except (OSError, ValueError, InvalidToken, imaplib.IMAP4.error) as error:
            return JsonResponse(dict(ok=False, message=failure(error)))
        return JsonResponse(dict(ok=True, message="✓ Подключение установлено"))
    obj.revision += 1
    obj.status = "Сохранено"
    obj.save()
    imap = (
        MailboxSettings.objects.select_for_update()
        .filter(mailbox=obj.mailbox, protocol="imap")
        .first()
    )
    if imap and (
        protocol == "imap" or imap.status not in ("В очереди", "Синхронизация…")
    ):
        imap.status = "В очереди"
        imap.save(update_fields=["status"])
        Job.objects.create(
            kind="imap", payload=dict(pk=imap.pk, revision=imap.revision)
        )
    if request.headers.get("Accept") == "application/json":
        return JsonResponse(
            dict(
                saved=True,
                ok=True,
                sync=bool(imap),
                message="В очереди" if protocol == "imap" else "✓ Сохранено",
            )
        )
    return redirect(f"/settings/#mail{index}")


def checked(result):
    status, data = result
    if status != "OK":
        raise ValueError
    return data


def synchronize(obj):
    with connection(obj) as client:
        folders = ["INBOX"]
        for line in checked(client.list()):
            if not line:
                continue
            match = re.match(rb'\((.*?)\) (?:NIL|"[^"]*") (.+)', line)
            if match:
                name = match[2].decode("ascii", errors="replace").strip('"')
                if b"\\sent" in match[1].lower().split() or name.lower() in (
                    "sent",
                    "sent items",
                    "sent messages",
                    "&BB4EQgQ,BEAEMAQyBDsENQQ9BD0ESwQ1-".lower(),
                ):
                    folders.append(name)
        for folder in dict.fromkeys(folders):
            checked(client.select('"' + folder + '"', readonly=True))
            validity = int(client.response("UIDVALIDITY")[1][0])
            known = set(
                Delivery.objects.filter(
                    mailbox=obj.mailbox, folder=folder, uidvalidity=validity
                ).values_list("uid", flat=True)
            )
            for uid in checked(client.uid("SEARCH", None, "ALL"))[0].split():
                if int(uid) in known:
                    continue
                parts = checked(client.uid("FETCH", uid, "(BODY.PEEK[])"))
                raw = next(p[1] for p in parts if isinstance(p, tuple))
                ingest(raw, (obj.mailbox, folder, validity, int(uid)))


def sync_one():
    with transaction.atomic():
        job = (
            Job.objects.select_for_update(skip_locked=True)
            .filter(status="pending", kind="imap")
            .first()
        )
        if not job:
            return False
        job.status = "running"
        job.save(update_fields=["status"])
    configs = MailboxSettings.objects.filter(protocol="imap", **job.payload)
    obj = configs.first()
    job.status = "done"
    if obj:
        configs.update(status="Синхронизация…")
        try:
            synchronize(obj)
        except Exception as error:
            configs.update(status=failure(error))
            job.status = "failed"
        else:
            configs.update(last_sync=timezone.now(), status="✓ Синхронизировано")
    job.save(update_fields=["status"])
    return True
