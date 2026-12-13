"""One read-only IMAP connection per selected folder, outside request transactions."""

import logging
import re
import select
import ssl
from threading import Event, Thread
from time import monotonic

from django.db import close_old_connections, connections
from django.utils import timezone

from .mailboxes import checked, connection, folders, refresh
from .models import Job, MailboxSettings

log = logging.getLogger(__name__)
KEEPALIVE = 9 * 60
IDLE = "Подключено (IDLE) 🟢"
POLL = "Подключено (опрос каждые 30 с) 🟢"
ERROR = "Ошибка соединения 🔴"


def idle_wait(client, stop, deadline, ready):
    # Python 3.12 imaplib has no idle(). Own the wire from IDLE to the
    # tagged completion only. No ordinary command is legal before DONE.
    sock = client.socket()
    client.send(b"BBIDLE IDLE\r\n")
    pending = b""
    accepted = ending = changed = False
    timeout = monotonic() + 12
    while True:
        now = monotonic()
        if accepted and not ending and (changed or stop.is_set() or now >= deadline):
            client.send(b"DONE\r\n")
            ending = True
            timeout = now + 12
        if (not accepted or ending) and now >= timeout:
            raise TimeoutError
        if b"\n" not in pending:
            buffered = isinstance(sock, ssl.SSLSocket) and sock.pending()
            if not buffered and not select.select([sock], [], [], 1)[0]:
                continue
            block = sock.recv(65536)
            if not block or len(pending) > 1000000:
                raise ConnectionError
            pending += block
            continue
        line, pending = pending.split(b"\n", 1)
        line = line.strip().upper()
        if line.startswith(b"+"):
            accepted = True
            ready()
        elif re.match(rb"^\* \d+ (EXISTS|RECENT)\b", line):
            changed = True
        elif line.startswith(b"* BYE"):
            raise ConnectionError
        elif line.startswith(b"BBIDLE "):
            if not ending or not line.startswith(b"BBIDLE OK"):
                raise ConnectionError
            return


def session(client, obj, folder, stop, fallback, on_folders=None):
    def status(value):
        if folder == obj.sync_folders[0]:
            close_old_connections()
            MailboxSettings.objects.filter(pk=obj.pk, revision=obj.revision).update(
                status=value, last_sync=timezone.now()
            )

    if on_folders:
        on_folders(folders(client, obj)[1:])
    cursor = refresh(client, obj, folder, stop=stop)
    if fallback or b"IDLE" not in checked(client.capability())[0].upper().split():
        status(POLL)
        while not stop.wait(30):
            close_old_connections()
            cursor = refresh(client, obj, folder, cursor, stop)
            status(POLL)
        return
    deadline = monotonic() + KEEPALIVE
    while not stop.is_set():
        # imaplib may already have consumed unsolicited EXISTS during FETCH.
        if client.response("EXISTS")[1][0] is not None:
            cursor = refresh(client, obj, folder, cursor, stop)
            continue
        idle_wait(client, stop, deadline, lambda: status(IDLE))
        if stop.is_set():
            return
        if monotonic() >= deadline:
            checked(client.noop())
            deadline = monotonic() + KEEPALIVE
        close_old_connections()
        cursor = refresh(client, obj, folder, cursor, stop)


def listen(obj, folder, stop):
    failures = 0
    sent = {}

    def discover(names):
        for name in names:
            if name not in sent or not sent[name].is_alive():
                sent[name] = spawn(obj, name, stop)

    while not stop.is_set():
        started = monotonic()
        try:
            with connection(obj) as client:
                session(
                    client,
                    obj,
                    folder,
                    stop,
                    failures >= 3,
                    on_folders=discover if folder == obj.sync_folders[0] else None,
                )
        except Exception as exc:
            failures = 1 if monotonic() - started >= KEEPALIVE else failures + 1
            log.warning("IMAP #%s: %s, retry in 10s", obj.pk, type(exc).__name__)
            if folder == obj.sync_folders[0]:
                MailboxSettings.objects.filter(pk=obj.pk, revision=obj.revision).update(
                    status=ERROR
                )
            stop.wait(10)
        finally:
            connections.close_all()


def spawn(obj, folder, stop):
    worker = Thread(target=listen, args=(obj, folder, stop), daemon=True)
    worker.start()
    return worker


class Watchers:
    def __init__(self):
        self.live = {}
        self.next_check = 0

    def update(self):
        if monotonic() < self.next_check:
            return
        self.next_check = monotonic() + 2
        # Continuous workers dispatch subscriptions. The --once command
        # keeps its synchronous one-shot import for diagnostics.
        pending = Job.objects.filter(kind="imap", status="pending")
        jobs = list(pending.values_list("pk", flat=True))
        configs = {
            (obj.pk, obj.revision): obj
            for obj in MailboxSettings.objects.filter(protocol="imap").exclude(host="")
        }
        for key, (stop, worker) in list(self.live.items()):
            if key not in configs or not worker.is_alive():
                stop.set()
                del self.live[key]
        for key, obj in configs.items():
            if key not in self.live:
                stop = Event()
                self.live[key] = (stop, spawn(obj, obj.sync_folders[0], stop))
        if jobs:
            pending.filter(pk__in=jobs).update(status="done")
