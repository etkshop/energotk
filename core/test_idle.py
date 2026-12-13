import imaplib
from socketserver import StreamRequestHandler, TCPServer
from threading import Event, Thread
from time import monotonic
from unittest.mock import MagicMock, patch

import pytest

from . import idle
from .models import MailboxSettings, Message, User

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def mailbox():
    return MailboxSettings.objects.create(
        mailbox="test@example.test",
        protocol="imap",
        host="mock",
        port=993,
        login="test",
    )


@pytest.mark.parametrize("event", [b"EXISTS", b"RECENT"])
def test_push(mailbox, event, client):
    stop = Event()
    markers = []
    body = b"From: buyer@example.test\r\nMessage-ID: <test@example.test>\r\nSubject: Request\r\n\r\nOrder"

    class MockIMAP(StreamRequestHandler):
        def handle(self):
            self.wfile.write(b"* PREAUTH Ready\r\n")
            while line := self.rfile.readline():
                tag, cmd = line.rstrip().split(b" ", 1)
                if cmd == b"CAPABILITY":
                    self.wfile.write(b"* CAPABILITY IMAP4rev1 IDLE\r\n")
                elif cmd.startswith(b"EXAMINE"):
                    self.wfile.write(b"* OK [UIDVALIDITY 9] valid\r\n")
                elif cmd.startswith(b"UID SEARCH"):
                    self.wfile.write(b"* SEARCH 1\r\n" if markers else b"* SEARCH\r\n")
                elif cmd == b"IDLE":
                    self.wfile.write(b"+ ready\r\n")
                    if not markers:
                        markers.append(monotonic())
                        self.wfile.write(b"* 1 " + event + b"\r\n")
                    else:
                        stop.set()
                        self.wfile.write(b"* 1 EXISTS\r\n")
                    assert self.rfile.readline() == b"DONE\r\n"
                elif cmd.startswith(b"UID FETCH"):
                    assert b"BODY.PEEK[]" in cmd
                    self.wfile.write(
                        b"* 1 FETCH (UID 1 BODY[] {%d}\r\n" % len(body)
                        + body
                        + b")\r\n"
                    )
                elif cmd == b"LOGOUT":
                    self.wfile.write(b"* BYE bye\r\n")
                    return
                self.wfile.write(tag + b" OK done\r\n")

    with TCPServer(("127.0.0.1", 0), MockIMAP) as server:
        Thread(target=server.handle_request, daemon=True).start()
        with imaplib.IMAP4(*server.server_address, timeout=3) as conn:
            idle.session(conn, mailbox, "INBOX", stop, False)
    assert Message.objects.get().body == "Order"
    assert monotonic() - markers[0] < 2
    client.force_login(User.objects.create_user("test"))
    page = client.get("/?sidebar=1")
    assert page.context["counts"]["new"] == 1
    assert b"Request" in page.content and b"<main>" not in page.content


def test_reconnect(mailbox):
    stop = MagicMock()
    stop.is_set.side_effect = [False, False, False, False, True]
    with (
        patch.object(idle, "connection") as connect,
        patch.object(idle, "session", side_effect=ConnectionResetError) as session,
    ):
        idle.listen(mailbox, "INBOX", stop)
    assert connect.call_count == 4
    assert stop.wait.call_args_list[0].args == (10,)
    assert session.call_args.args[4] is True


def test_fallback(mailbox):
    stop = Event()
    conn = MagicMock()
    conn.capability.return_value = ("OK", [b"IMAP4rev1"])
    with (
        patch.object(idle, "refresh") as refresh,
        patch.object(stop, "wait", side_effect=[False, True]) as wait,
    ):
        idle.session(conn, mailbox, "INBOX", stop, False)
        assert refresh.call_count == 2
        assert wait.call_args.args == (30,)
    mailbox.refresh_from_db()
    assert "30" in mailbox.status


def test_keepalive(mailbox):
    stop = Event()
    conn = MagicMock()
    conn.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])
    conn.response.return_value = ("EXISTS", [None])
    conn.noop.return_value = ("OK", [])

    def wait(client, event, deadline, ready):
        ready()
        assert deadline == 540

    with (
        patch.object(idle, "refresh", side_effect=[(1, 0), (1, 0)]) as sync,
        patch.object(idle, "idle_wait", side_effect=wait),
        patch.object(idle, "monotonic", side_effect=[0, 540, 540]),
        patch.object(stop, "is_set", side_effect=[False, False, True]),
    ):
        idle.session(conn, mailbox, "INBOX", stop, False)
        conn.noop.assert_called_once()
        assert sync.call_count == 2


def test_watchers(mailbox):
    from .models import Job

    job = Job.objects.create(
        kind="imap", payload=dict(pk=mailbox.pk, revision=mailbox.revision)
    )
    watchers = idle.Watchers()
    with (
        patch.object(idle, "spawn") as spawn,
        patch.object(idle, "monotonic", side_effect=[1, 1, 4, 4, 7, 7]),
    ):
        watchers.update()
        watchers.update()
        spawn.assert_called_once()
        stop = spawn.call_args.args[2]
        mailbox.revision += 1
        mailbox.save()
        watchers.update()
        assert stop.is_set() and spawn.call_count == 2
        job.refresh_from_db()
        assert job.status == "done"
