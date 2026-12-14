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
@pytest.mark.parametrize("folder", ["INBOX", "INBOX/Менеджеры/Олеся"])
def test_push(mailbox, event, client, folder):
    mailbox.sync_folders = list(dict.fromkeys(["INBOX", folder]))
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
            if folder == "INBOX":
                idle.session(conn, mailbox, folder, stop, False)
            else:
                group = idle.Subscriptions(mailbox)
                with patch.object(idle, "connection") as connect:
                    connect.return_value.__enter__.return_value = conn
                    # Stop after the server acknowledges the second IDLE.
                    group.cancel = stop
                    group.start("INBOX")
                    group.workers[0].join(4)
                    assert not group.workers[0].is_alive()
    assert Message.objects.get().folder == folder
    assert Message.objects.get().body == "Order"
    assert monotonic() - markers[0] < 2
    client.force_login(User.objects.create_user("test"))
    page = client.get("/?sidebar=1")
    assert page.context["rows"].count() == 1
    assert b"Request" in page.content and b"<main>" not in page.content


def test_reconnect(mailbox):
    mailbox.available_folders = ["INBOX"]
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
    conn.noop.return_value = ("OK", [])
    mailbox.sync_folders = ["INBOX"]
    with (
        patch.object(idle, "refresh") as refresh,
        patch.object(stop, "wait", side_effect=[False, True]) as wait,
    ):
        idle.session(conn, mailbox, "INBOX", stop, False)
        assert refresh.call_count == 2
        assert 14 < wait.call_args.args[0] <= 15
    mailbox.refresh_from_db()
    assert "15" in mailbox.status


def test_keepalive(mailbox):
    stop = Event()
    mailbox.sync_folders = ["INBOX"]
    conn = MagicMock()
    conn.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])
    conn.response.return_value = ("EXISTS", [None])
    conn.noop.return_value = ("OK", [])

    def wait(client, event, deadline, ready, **kwargs):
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


def test_folder_status(mailbox, caplog):
    mailbox.sync_folders = ["INBOX", "INBOX/Менеджеры/Олеся", "Sent", "A", "B"]
    group = idle.Subscriptions(mailbox)
    with caplog.at_level("INFO"):
        for name in mailbox.sync_folders:
            group.ready(name)
    mailbox.refresh_from_db()
    assert "IDLE: INBOX, INBOX/Менеджеры/Олеся (+3)" in mailbox.status
    assert "Олеся" not in caplog.text
    assert "INBOX/" in caplog.text


def test_folder_limit(mailbox):
    mailbox.sync_folders = ["Sent", "INBOX", "INBOX/Sales"]
    stop = Event()
    conn = MagicMock()
    conn.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])
    conn.noop.return_value = ("OK", [])
    conn.response.return_value = ("EXISTS", [None])

    group = idle.Subscriptions(mailbox)

    def wait(client, event, deadline, ready, **kwargs):
        ready()
        if wait_mock.call_count == 1:
            assert group.cancel.wait(2) and kwargs["interrupt"]()
        else:
            assert 0 < deadline - monotonic() <= 15
            stop.set()

    with (
        patch.object(idle, "connection", side_effect=ConnectionRefusedError),
        patch.object(idle, "idle_wait", side_effect=wait) as wait_mock,
        patch.object(idle, "refresh", return_value=(1, 0)) as sync,
    ):
        idle.session(conn, mailbox, "INBOX", stop, False, group)
    assert [c.args[2] for c in sync.call_args_list][-3:] == [
        "Sent",
        "INBOX/Sales",
        "INBOX",
    ]
    conn.noop.assert_called_once()
    mailbox.refresh_from_db()
    assert "IDLE: INBOX" in mailbox.status and "15" in mailbox.status
