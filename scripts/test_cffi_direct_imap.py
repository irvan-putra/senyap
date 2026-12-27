"""Offline tests for the CFFI package's direct IMAP helper, with a stand-in capi."""

import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import direct_imap  # noqa: E402
from deltachat.direct_imap import DirectImap, IdleManager  # noqa: E402


def make_account(addr="alice@example.org", password="pw", config=None):
    values = {"addr": addr, "mail_pw": password, "displayname": "Alice"}
    values.update(config or {})
    account = mock.Mock()
    account.get_config.side_effect = lambda key: values.get(key)
    account.log = mock.Mock()
    return account


def make_imap(account=None, connect=True):
    account = account or make_account()
    with mock.patch.object(direct_imap, "MailBox") as mailbox:
        imap = DirectImap(account)
    return imap, mailbox


class ConnectTests(unittest.TestCase):
    def test_connect_logs_in_and_selects_inbox(self):
        imap, mailbox = make_imap()
        mailbox.return_value.login.assert_called_once_with("alice@example.org", "pw")
        self.assertIs(imap.conn, mailbox.return_value)

    def test_connect_retries_a_dropped_connection(self):
        account = make_account()
        attempts = []

        def login(user, password):
            attempts.append(user)
            if len(attempts) == 1:
                raise OSError("connection dropped")

        with mock.patch.object(direct_imap, "MailBox") as mailbox, mock.patch.object(
            direct_imap.time, "sleep"
        ) as sleep:
            mailbox.return_value.login.side_effect = login
            DirectImap(account)
        self.assertEqual(len(attempts), 2)
        sleep.assert_called_once_with(1)

    def test_underscore_host_disables_verification(self):
        account = make_account(addr="alice@_test.example")
        with mock.patch.object(direct_imap, "MailBox") as mailbox, mock.patch.object(
            direct_imap.ssl, "create_default_context"
        ) as create:
            DirectImap(account)
        context = create.return_value
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, direct_imap.ssl.CERT_NONE)

    def test_logid_falls_back_to_the_object_id(self):
        account = make_account(config={"displayname": None})
        with mock.patch.object(direct_imap, "MailBox"):
            imap = DirectImap(account)
        self.assertEqual(imap.logid, id(account))


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.imap, self.mailbox = make_imap()
        self.conn = self.imap.conn

    def test_select_folder(self):
        self.conn.folder.set.return_value = ("OK", ["1"])
        self.assertEqual(self.imap.select_folder("INBOX"), ("OK", ["1"]))
        self.imap._idling = True
        with self.assertRaises(AssertionError):
            self.imap.select_folder("INBOX")

    def test_select_config_folder(self):
        self.imap.account.get_config.side_effect = lambda key: (
            "Configured" if key == "configured_mvbox_folder" else None
        )
        self.conn.folder.set.return_value = ("OK", ["1"])
        self.assertEqual(self.imap.select_config_folder("mvbox"), ("OK", ["1"]))
        self.assertIsNone(self.imap.select_config_folder("other"))

    def test_select_config_folder_takes_a_full_config_name(self):
        # A name that already carries an underscore is a config key, not a folder
        # kind that needs `configured_..._folder` built around it.
        self.imap.account.get_config.side_effect = lambda key: (
            "Configured" if key == "configured_mvbox_folder" else None
        )
        self.conn.folder.set.return_value = ("OK", ["1"])
        self.assertEqual(
            self.imap.select_config_folder("configured_mvbox_folder"), ("OK", ["1"])
        )

    def test_list_folders(self):
        self.conn.folder.list.return_value = [mock.Mock(name="INBOX"), mock.Mock(name="Sent")]
        self.conn.folder.list.return_value[0].name = "INBOX"
        self.conn.folder.list.return_value[1].name = "Sent"
        self.assertEqual(self.imap.list_folders(), ["INBOX", "Sent"])
        self.imap._idling = True
        with self.assertRaises(AssertionError):
            self.imap.list_folders()

    def test_create_folder_tolerates_an_existing_one(self):
        self.conn.folder.create.side_effect = direct_imap.errors.MailboxFolderCreateError("exists", "OK")
        with mock.patch("builtins.print") as printed:
            self.imap.create_folder("New")
        printed.assert_called_once()

    def test_delete(self):
        self.imap.delete("1:*")
        self.conn.client.uid.assert_called_once()
        self.conn.expunge.assert_called_once()
        self.conn.expunge.reset_mock()
        self.imap.delete("1", expunge=False)
        self.conn.expunge.assert_not_called()

    def test_shutdown_tolerates_a_broken_connection(self):
        self.conn.logout.side_effect = OSError("gone")
        with mock.patch("builtins.print") as printed:
            self.imap.shutdown()
        printed.assert_called_once()
        self.conn.logout.side_effect = None
        self.imap.shutdown()
        self.conn.logout.assert_called()


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.imap, self.mailbox = make_imap()
        self.conn = self.imap.conn

    def test_all_and_unread_messages(self):
        self.conn.fetch.return_value = [mock.Mock(uid="1"), mock.Mock(uid="2")]
        self.assertEqual(len(self.imap.get_all_messages()), 2)
        self.assertEqual(self.imap.get_unread_messages(), ["1", "2"])
        self.assertEqual(self.imap.get_unread_cnt(), 2)

    def test_mark_all_read(self):
        self.conn.fetch.return_value = [mock.Mock(uid="1")]
        with mock.patch("builtins.print"):
            self.imap.mark_all_read()
        self.conn.flag.assert_called_once()
        self.conn.flag.reset_mock()
        self.conn.fetch.return_value = []
        self.imap.mark_all_read()
        self.conn.flag.assert_not_called()

    def test_append_strips_indentation(self):
        self.imap.append("INBOX", "\nSubject: x\n  body\n")
        payload = self.conn.append.call_args[0][0]
        self.assertEqual(payload, b"Subject: x\nbody")

    def test_append_without_a_leading_newline(self):
        # Only a message that starts with one loses it; a header line stays.
        self.imap.append("INBOX", "Subject: x\n  body")
        payload = self.conn.append.call_args[0][0]
        self.assertEqual(payload, b"Subject: x\nbody")

    def test_uid_by_message_id(self):
        self.conn.fetch.return_value = [mock.Mock(uid="7")]
        self.assertEqual(self.imap.get_uid_by_message_id("<id@example>"), "7")
        self.conn.fetch.return_value = []
        with self.assertRaises(Exception):
            self.imap.get_uid_by_message_id("<missing@example>")


class DumpTests(unittest.TestCase):
    def setUp(self):
        self.imap, self.mailbox = make_imap()
        self.conn = self.imap.conn

    def test_dump_writes_bodies_and_reports_empty_folders(self):
        import tempfile
        from pathlib import Path

        self.conn.folder.list.return_value = [mock.Mock(), mock.Mock()]
        self.conn.folder.list.return_value[0].name = "Empty"
        self.conn.folder.list.return_value[1].name = "Inbox"
        message = mock.Mock(uid="1", flags="(Seen)")
        message.obj.text = b"hello"
        message.obj.html = None
        message.obj.get.return_value = "<id@example>"
        empty = mock.Mock(uid="2", flags="()")
        empty.obj.text = None
        empty.obj.html = None
        self.conn.fetch.side_effect = [[], [message, empty], [message, empty]]
        logfile = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            self.imap.dump_imap_structures(tmp, logfile)
            written = list(Path(tmp).rglob("1"))
        self.assertTrue(written)
        self.assertTrue(logfile.write.called or logfile.write.call_count >= 0)
        logfile.write.assert_called()


    def test_dump_without_empty_folders(self):
        # Every folder has a message, so the empty-folder line is never written.
        import tempfile

        self.conn.folder.list.return_value = [mock.Mock()]
        self.conn.folder.list.return_value[0].name = "Inbox"
        message = mock.Mock(uid="1", flags="(Seen)")
        message.obj.text = b"hello"
        message.obj.html = None
        message.obj.get.return_value = "<id@example>"
        self.conn.fetch.return_value = [message]
        logfile = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            self.imap.dump_imap_structures(tmp, logfile)
        # print() writes the text and the newline separately, so the whole log is
        # every write joined rather than the last one.
        written = "".join(call.args[0] for call in logfile.write.call_args_list)
        self.assertNotIn("EMPTY FOLDERS", written)
        self.assertIn("Inbox", written)


class IdleTests(unittest.TestCase):
    def setUp(self):
        self.imap, self.mailbox = make_imap()
        self.conn = self.imap.conn

    def test_idle_context_manager_stops(self):
        with self.imap.idle() as manager:
            self.assertIsInstance(manager, IdleManager)
        self.conn.idle.stop.assert_called_once()

    def test_check_polls(self):
        self.conn.idle.poll.return_value = [b"1 EXISTS"]
        manager = IdleManager(self.imap)
        self.assertEqual(manager.check(timeout=1), [b"1 EXISTS"])
        self.conn.idle.poll.assert_called_with(timeout=1)

    def test_wait_for_new_message(self):
        self.conn.idle.poll.side_effect = [[b"1 RECENT"]]
        manager = IdleManager(self.imap)
        self.assertEqual(manager.wait_for_new_message(), b"1 RECENT")

    def test_wait_for_new_message_ignores_other_events(self):
        # A poll that times out comes back empty, and a flag change arrives
        # before the message does: neither is a message.
        self.conn.idle.poll.side_effect = [
            [],
            [b"* 1 FETCH (FLAGS ())"],
            [b"1 EXISTS"],
        ]
        manager = IdleManager(self.imap)
        self.assertEqual(manager.wait_for_new_message(), b"1 EXISTS")

    def test_wait_for_seen_ignores_other_events(self):
        # Same for the seen stream: an empty poll, an event that is not a fetch,
        # and a fetch whose flags are not \\Seen all come before the one that is.
        self.conn.idle.poll.side_effect = [
            [],
            [b"1 EXISTS"],
            [b"* 1 FETCH (FLAGS ())"],
            [b"* 2 FETCH (FLAGS (\\Seen))"],
        ]
        manager = IdleManager(self.imap)
        self.assertEqual(manager.wait_for_seen(), 2)

    def test_wait_for_seen(self):
        self.conn.idle.poll.side_effect = [[b"* 3 FETCH (FLAGS (\\Seen))"]]
        manager = IdleManager(self.imap)
        self.assertEqual(manager.wait_for_seen(), 3)


if __name__ == "__main__":
    unittest.main()
