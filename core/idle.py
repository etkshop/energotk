"""One read-only IMAP connection per selected folder, outside request transactions."""

import logging
import re
import select
import ssl
from hashlib import sha256
from threading import Event, Lock, Thread
from time import monotonic

from django.db import close_old_connections, connections
from django.utils import timezone

from .mailboxes import checked, connection, folders, refresh
from .models import Job, MailboxSettings

log = logging.getLogger(__name__)
KEEPALIVE = 9 * 60
log.setLevel(logging.INFO)
if not log.hasHandlers():
    log.addHandler(logging.StreamHandler())
ERROR = "Ошибка соединения 🔴"


def idle_wait(client, stop, deadline, ready, interrupt=lambda: False):
    # Python 3.12 imaplib has no idle(). Own the wire from IDLE to the
    # tagged completion only. No ordinary command is legal before DONE.
    sock = client.socket()
    client.send(b"BBIDLE IDLE\r\n")
    pending = b""
    accepted = ending = changed = False
    timeout = monotonic() + 12
    while True:
        now = monotonic()
        if (
            accepted
            and not ending
            and (changed or interrupt() or stop.is_set() or now >= deadline)
        ):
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


class Subscriptions:
    def __init__(self, obj):
        self.obj = obj
        self.cancel = Event()
        self.lock = Lock()
        self.active = set()
        self.started = False
        self.workers = []

    def status(self, value):
        close_old_connections()
        MailboxSettings.objects.filter(
            pk=self.obj.pk, revision=self.obj.revision
        ).update(status=value, last_sync=timezone.now())

    def ready(self, folder):
        with self.lock:
            if self.cancel.is_set():
                return
            first = folder not in self.active
            self.active.add(folder)
            names = [name for name in self.obj.sync_folders if name in self.active]
            if first:
                log.info("IMAP #%s IDLE: %s", self.obj.pk, safe_names(names))
            self.status("IDLE: " + summary(names) + " 🟢")

    def fail(self):
        with self.lock:
            self.cancel.set()

    def start(self, primary):
        self.ready(primary)
        if not self.started:
            self.started = True
            for name in self.obj.sync_folders:
                if name != primary and not self.cancel.is_set():
                    self.workers.append(spawn(self.obj, name, self.cancel, self))


def summary(names):
    return ", ".join(names[:2]) + (f" (+{len(names) - 2})" if len(names) > 2 else "")


def safe_names(names):
    # Folder names may contain employees' names or customer addresses.
    return ", ".join(
        "/".join(
            part
            if part in ("INBOX", "Sent", "Менеджеры", "Отправленные")
            else "#" + sha256(part.encode()).hexdigest()[:8]
            for part in name.split("/")
        )
        for name in names
    )


def poll(client, obj, primary, stop, group, keep_idle):
    group.fail()
    for worker in group.workers:
        worker.join()
    names = [name for name in obj.sync_folders if name != primary] + [primary]
    log.warning("IMAP #%s poll 15s: %s", obj.pk, safe_names(names))
    cursors = {}
    while not stop.is_set():
        deadline = monotonic() + 15
        checked(client.noop())
        errors = []
        for name in names:
            if stop.is_set():
                return
            close_old_connections()
            try:
                cursors[name] = refresh(
                    client, obj, name, cursors.get(name), stop, reselect=True
                )
            except ValueError:
                errors.append(name)
        status = "Опрос каждые 15 с: " + summary([n for n in names if n not in errors])
        if errors:
            status += " · Ошибка: " + summary(errors)
        group.status(status)
        if keep_idle and primary not in errors:
            while not stop.is_set() and monotonic() < deadline:
                idle_wait(
                    client,
                    stop,
                    deadline,
                    lambda: group.status(f"IDLE: {primary} · {status}"),
                )
                if not stop.is_set() and monotonic() < deadline:
                    cursors[primary] = refresh(
                        client, obj, primary, cursors[primary], stop
                    )
        elif stop.wait(max(0, deadline - monotonic())):
            return


def session(client, obj, folder, stop, fallback, group=None, child=False):
    group = group or Subscriptions(obj)
    if fallback or b"IDLE" not in checked(client.capability())[0].upper().split():
        if child:
            group.fail()
            return
        return poll(client, obj, folder, stop, group, False)
    cursor = refresh(client, obj, folder, stop=stop)
    deadline = monotonic() + KEEPALIVE
    while not stop.is_set():
        if client.response("EXISTS")[1][0] is not None:
            cursor = refresh(client, obj, folder, cursor, stop)
            continue
        if child:
            idle_wait(client, stop, deadline, lambda: group.ready(folder))
        else:
            idle_wait(
                client,
                stop,
                deadline,
                lambda: group.start(folder),
                interrupt=group.cancel.is_set,
            )
            if group.cancel.is_set() and not stop.is_set():
                return poll(client, obj, folder, stop, group, True)
        if stop.is_set():
            return
        if monotonic() >= deadline:
            checked(client.noop())
            deadline = monotonic() + KEEPALIVE
        close_old_connections()
        cursor = refresh(client, obj, folder, cursor, stop)


def listen(obj, folder, stop, parent=None):
    failures = 0
    while not stop.is_set():
        started = monotonic()
        group = parent or Subscriptions(obj)
        try:
            with connection(obj) as client:
                if not parent:
                    names = folders(client, obj)
                    folder = "INBOX" if "INBOX" in names else names[0]
                    log.info("IMAP #%s sync: %s", obj.pk, safe_names(names))
                session(client, obj, folder, stop, failures >= 3, group, bool(parent))
        except Exception as exc:
            group.fail()
            if parent:
                log.warning(
                    "IMAP #%s folder: %s, switching to poll", obj.pk, type(exc).__name__
                )
                return
            failures = 1 if monotonic() - started >= KEEPALIVE else failures + 1
            log.warning("IMAP #%s: %s, retry in 10s", obj.pk, type(exc).__name__)
            group.status(ERROR)
            stop.wait(10)
        finally:
            if not parent:
                group.fail()
            connections.close_all()


def spawn(obj, folder, stop, parent=None):
    worker = Thread(target=listen, args=(obj, folder, stop, parent), daemon=True)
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
