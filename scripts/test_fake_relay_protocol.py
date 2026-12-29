"""Drives the fake relay over a real connection.

`test_fake_relay.py` checks the relay through the client, which only touches
the commands the client happens to send. This file speaks IMAP and SMTP to it
directly, so every command the relay answers is exercised the way a client
would: one TLS connection, tagged commands, and the replies read back.
"""

import base64
import importlib.util
import json
import pathlib
import io
import os
import socket
import ssl
import sys
import time
import unittest
import urllib.parse
import urllib.request
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent

_spec = importlib.util.spec_from_file_location("fake_relay", HERE / "fake_relay.py")
fake_relay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fake_relay)

DOMAIN = "_relay.test"


class Connection:
    """One TLS connection to the relay, with tagged IMAP commands."""

    def __init__(self, port, smtp=False):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.socket = context.wrap_socket(
            socket.create_connection(("127.0.0.1", port), timeout=10)
        )
        self.reader = self.socket.makefile("rb")
        self.smtp = smtp
        self.greeting = self.reader.readline().decode().strip()

    def send(self, line):
        self.socket.sendall(line.encode() + b"\r\n")

    def read(self):
        raw = self.reader.readline()
        if not raw:
            raise EOFError("the relay closed the connection")
        return raw.decode(errors="replace").strip()

    def read_until(self, tag):
        lines = []
        while True:
            line = self.read()
            lines.append(line)
            if line.startswith(f"{tag} "):
                return lines

    def command(self, tag, text):
        self.send(f"{tag} {text}")
        return self.read_until(tag)

    def close(self):
        self.reader.close()
        self.socket.close()


class RelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain=DOMAIN)
        cls.relay.start(https_port=0)

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def setUp(self):
        self.conn = Connection(self.relay.imap_port)
        self.assertEqual(self.conn.greeting, "* OK fake relay ready")
        self.address, self.password = self.relay.new_account()
        self.conn.command("a1", f'LOGIN "{self.address}" "{self.password}"')

    def tearDown(self):
        self.conn.close()

    def idling_for(self, address):
        """How many connections for an address the relay says are idling."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        url = (
            f"https://127.0.0.1:{self.relay.https_port}/idling?address="
            + urllib.parse.quote(address, safe="")
        )
        with urllib.request.urlopen(url, timeout=10, context=context) as response:
            return json.loads(response.read())["idling"]

    def deliver(self, text="hello"):
        self.relay.store.deliver(f"Subject: {text}\r\n\r\n{text}\r\n".encode(), [self.address])

    # -- the session ----------------------------------------------------

    def test_capability_lists_what_the_relay_speaks(self):
        lines = self.conn.command("c1", "CAPABILITY")
        self.assertIn("* CAPABILITY", lines[0])
        self.assertTrue(lines[-1].startswith("c1 OK"))

    def test_a_wrong_password_is_refused_and_changes_nothing(self):
        # core's configure error paths wait for exactly this: an authentication
        # failure, not a silent reset of the account's password.
        address, password = self.relay.new_account()
        conn = Connection(self.relay.imap_port)
        self.addCleanup(conn.close)
        lines = conn.command("w1", 'LOGIN "%s" "wrong"' % address)
        self.assertIn("[AUTHENTICATIONFAILED]", lines[-1])
        lines = conn.command("w2", 'LOGIN "%s" "%s"' % (address, password))
        self.assertTrue(lines[-1].startswith("w2 OK"))

    def test_noop_and_id_and_namespace_answer(self):
        self.assertTrue(self.conn.command("n1", "NOOP")[-1].startswith("n1 OK"))
        self.assertTrue(self.conn.command("n2", 'ID ("name" "x")')[-1].startswith("n2 OK"))
        self.assertIn('""', self.conn.command("n3", "NAMESPACE")[0])

    def test_idling_counts_the_sessions_in_idle_for_an_address(self):
        self.assertEqual(self.idling_for(self.address), 0)
        self.conn.command("i1", 'SELECT "INBOX"')
        self.conn.send("i2 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.assertEqual(self.idling_for(self.address), 1)
        self.conn.send("DONE")
        self.assertIn("i2 OK", self.conn.read())
        self.assertEqual(self.idling_for(self.address), 0)

    def test_a_closed_session_stops_counting_as_idling(self):
        self.conn.command("i1", 'SELECT "INBOX"')
        self.conn.send("i2 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.assertEqual(self.idling_for(self.address), 1)
        self.conn.close()
        self.conn = Connection(self.relay.imap_port)
        # The session is dropped when the relay's thread reads the end of the
        # socket, which is not the instant the client closes it.
        time.sleep(0.5)
        self.assertEqual(self.idling_for(self.address), 0)

    def test_logout_ends_the_session(self):
        self.conn.send("l1 LOGOUT")
        self.assertIn("BYE", self.conn.read())
        self.assertIn("l1 OK", self.conn.read())

    def test_a_command_before_login_is_refused(self):
        conn = Connection(self.relay.imap_port)
        try:
            lines = conn.command("q1", 'LIST "" "*"')
            self.assertIn("NO not authenticated", lines[0])
        finally:
            conn.close()

    def test_a_connection_at_end_of_stream_raises_on_read(self):
        conn = Connection(self.relay.imap_port)
        real_reader = conn.reader
        conn.reader = io.BytesIO(b"")
        try:
            with self.assertRaises(EOFError):
                conn.read()
        finally:
            real_reader.close()
            conn.socket.close()

    def test_a_malformed_command_is_refused(self):
        self.conn.send("nonsense")
        self.assertIn("BAD", self.conn.read())

    def test_an_unsupported_command_is_refused(self):
        self.conn.send("x1 FETCHBOGUS")
        self.assertIn("BAD unsupported", self.conn.read())

    # -- mailboxes ------------------------------------------------------

    def test_list_and_lsub_show_the_inbox(self):
        lines = self.conn.command("m1", 'LIST "" "*"')
        self.assertTrue(any("INBOX" in line for line in lines))
        lines = self.conn.command("m2", 'LSUB "" "*"')
        self.assertTrue(lines[-1].startswith("m2 OK"))

    def test_status_reports_counts(self):
        self.deliver()
        lines = self.conn.command("s1", "STATUS INBOX (MESSAGES UIDNEXT UIDVALIDITY UNSEEN)")
        self.assertIn('* STATUS "INBOX"', lines[0])
        self.assertIn("MESSAGES 1", lines[0])

    def test_create_subscribe_delete_a_mailbox(self):
        self.assertTrue(self.conn.command("b1", "CREATE Drafts")[-1].startswith("b1 OK"))
        self.assertTrue(self.conn.command("b2", "SUBSCRIBE Drafts")[-1].startswith("b2 OK"))
        self.assertTrue(self.conn.command("b3", "UNSUBSCRIBE Drafts")[-1].startswith("b3 OK"))
        self.assertTrue(self.conn.command("b4", "DELETE Drafts")[-1].startswith("b4 OK"))

    def test_select_examine_unselect_and_close(self):
        self.deliver()
        lines = self.conn.command("x1", "SELECT INBOX")
        self.assertTrue(any("EXISTS" in line for line in lines))
        lines = self.conn.command("x2", "EXAMINE INBOX")
        self.assertTrue(lines[-1].startswith("x2 OK"))
        self.assertTrue(self.conn.command("x3", "UNSELECT")[-1].startswith("x3 OK"))
        self.conn.command("x4", "SELECT INBOX")
        self.assertTrue(self.conn.command("x5", "CLOSE")[-1].startswith("x5 OK"))

    def test_a_command_needing_a_selected_mailbox_is_refused(self):
        lines = self.conn.command("y1", "FETCH 1 (BODY[])")
        self.assertIn("NO", lines[0])

    # -- messages -------------------------------------------------------

    def test_fetch_by_sequence_and_by_uid(self):
        self.deliver("one")
        self.conn.command("f0", "SELECT INBOX")
        lines = self.conn.command("f1", "FETCH 1 (BODY.PEEK[])")
        self.assertTrue(any(b"one" in line.encode() or "one" in line for line in lines))
        lines = self.conn.command("f2", "UID FETCH 1 (FLAGS)")
        self.assertTrue(any("FLAGS" in line for line in lines))

    def test_fetch_of_a_missing_message_answers_empty(self):
        self.conn.command("g0", "SELECT INBOX")
        lines = self.conn.command("g1", "FETCH 99 (BODY[])")
        self.assertTrue(lines[-1].startswith("g1 OK"))

    def test_store_sets_and_clears_flags(self):
        self.deliver()
        self.conn.command("t0", "SELECT INBOX")
        lines = self.conn.command("t1", "STORE 1 +FLAGS (\\Seen)")
        self.assertTrue(any("FLAGS" in line for line in lines))
        lines = self.conn.command("t2", "STORE 1 -FLAGS (\\Seen)")
        self.assertTrue(lines[-1].startswith("t2 OK"))
        lines = self.conn.command("t3", "STORE 1 FLAGS (\\Deleted)")
        self.assertTrue(lines[-1].startswith("t3 OK"))

    def test_search_and_sort_find_the_message(self):
        self.deliver("findme")
        self.conn.command("q0", "SELECT INBOX")
        lines = self.conn.command("q1", "SEARCH ALL")
        self.assertIn("* SEARCH", lines[0])
        lines = self.conn.command("q2", "SORT (DATE) UTF-8 ALL")
        self.assertTrue(lines[-1].startswith("q2 OK"))

    def test_append_puts_a_message_in_a_mailbox(self):
        message = "Subject: appended\r\n\r\nbody\r\n"
        self.conn.send(f"s1 APPEND INBOX {{{len(message)}}}")
        self.assertIn("+", self.conn.read())
        self.conn.send(message)
        self.assertTrue(self.conn.read().startswith("s1 OK"))
        lines = self.conn.command("s2", "STATUS INBOX (MESSAGES)")
        self.assertIn("* STATUS", lines[0])

    def test_a_delivery_without_envelope_uses_the_headers(self):
        self.relay.store.deliver(
            f"To: {self.address}\r\nSubject: header only\r\n\r\nbody\r\n".encode()
        )
        self.assertEqual(len(self.relay.inbox(self.address).messages), 1)

    def test_a_verbose_delivery_names_the_watchers(self):
        with mock.patch.dict(os.environ, {"FAKE_RELAY_VERBOSE": "1"}):
            with mock.patch("builtins.print") as printed:
                self.relay.store.deliver(b"Subject: x\r\n\r\nx\r\n", [self.address])
        lines = [call.args for call in printed.call_args_list if call.args]
        self.assertTrue(any(line[0] == "DELIVER" for line in lines))

    def test_move_moves_a_message_between_mailboxes(self):
        self.deliver()
        self.conn.command("v0", "SELECT INBOX")
        self.conn.command("v1", "CREATE Archive")
        lines = self.conn.command("v2", "UID MOVE 1 Archive")
        self.assertTrue(lines[-1].startswith("v2 OK"))

    def test_close_expunges_the_deleted_message(self):
        self.deliver()
        self.conn.command("z0", "SELECT INBOX")
        self.conn.command("z1", "STORE 1 FLAGS (\\Deleted)")
        self.assertTrue(self.conn.command("z2", "CLOSE")[-1].startswith("z2 OK"))
        lines = self.conn.command("z3", "SELECT INBOX")
        self.assertIn("* 0 EXISTS", lines[0])

    def test_expunge_removes_a_deleted_message(self):
        self.deliver()
        self.conn.command("e0", "SELECT INBOX")
        self.conn.command("e1", "STORE 1 FLAGS (\\Deleted)")
        lines = self.conn.command("e2", "EXPUNGE")
        self.assertTrue(any("EXPUNGE" in line for line in lines))

    def test_expunge_reports_each_message_it_removed(self):
        # RFC 3501 7.4.1: a client numbers its messages by what the server
        # reports, so an EXPUNGE with no untagged response leaves it holding a
        # message the server has already dropped.
        self.deliver("keep")
        self.deliver("drop")
        self.conn.command("ee1", "SELECT INBOX")
        self.conn.command("ee2", "STORE 2 +FLAGS (\\Deleted)")
        self.assertIn("* 2 EXPUNGE", self.conn.command("ee3", "EXPUNGE"))

    def test_move_reports_the_new_uid_and_the_expunge(self):
        # UIDPLUS and MOVE are advertised in CAPABILITY, so the responses they
        # promise have to arrive: the new UID in the target and the removal
        # from the source.
        self.deliver()
        self.conn.command("mv1", "SELECT INBOX")
        self.conn.command("mv2", "CREATE Archive")
        lines = self.conn.command("mv3", 'UID MOVE 1 "Archive"')
        self.assertTrue(any(line.startswith("* OK [COPYUID 1 1 1]") for line in lines))
        self.assertIn("* 1 EXPUNGE", lines)

    def test_copy_leaves_the_original_and_reports_the_new_uid(self):
        self.deliver()
        self.conn.command("cp1", "SELECT INBOX")
        self.conn.command("cp2", "CREATE Archive")
        lines = self.conn.command("cp3", 'COPY 1 "Archive"')
        self.assertTrue(any(line.startswith("* OK [COPYUID 1 1 1]") for line in lines))
        self.assertEqual(len(self.relay.inbox(self.address).messages), 1)
        archive = self.relay.store.account(self.address).mailbox("Archive")
        self.assertEqual(len(archive.messages), 1)

    def other_connection(self, mailbox=None):
        """A second connection for the same account, optionally with a mailbox open."""
        other = Connection(self.relay.imap_port)
        self.addCleanup(other.close)
        other.command("o1", f'LOGIN "{self.address}" "{self.password}"')
        if mailbox is not None:
            other.command("o2", f'SELECT "{mailbox}"')
        return other

    def test_uid_copy_keeps_the_original_and_reports_the_new_uid(self):
        self.deliver()
        self.conn.command("uc1", "SELECT INBOX")
        self.conn.command("uc2", "CREATE Archive")
        lines = self.conn.command("uc3", 'UID COPY 1 "Archive"')
        self.assertTrue(any(line.startswith("* OK [COPYUID 1 1 1]") for line in lines))
        self.assertEqual(len(self.relay.inbox(self.address).messages), 1)
        archive = self.relay.store.account(self.address).mailbox("Archive")
        self.assertEqual(len(archive.messages), 1)

    def test_copy_needs_a_selected_mailbox(self):
        self.conn.command("cn1", "CREATE Archive")
        self.assertIn("NO no mailbox selected", self.conn.command("cn2", 'COPY 1 "Archive"')[-1])

    def test_copy_without_a_sequence_is_refused(self):
        self.conn.command("cb1", "SELECT INBOX")
        self.assertIn("BAD COPY needs", self.conn.command("cb2", "COPY")[0])

    def test_copy_of_a_message_that_is_not_there_answers_ok(self):
        # Nothing was copied, so there is no COPYUID to report and no mail to
        # announce; the command still succeeds, which is what a client expects.
        self.conn.command("cm1", "SELECT INBOX")
        self.conn.command("cm2", "CREATE Archive")
        lines = self.conn.command("cm3", 'UID COPY 99 "Archive"')
        self.assertTrue(lines[-1].startswith("cm3 OK"))
        self.assertFalse(any("COPYUID" in line for line in lines))

    def test_move_of_a_message_that_is_not_there_answers_ok(self):
        self.conn.command("mm1", "SELECT INBOX")
        self.conn.command("mm2", "CREATE Archive")
        lines = self.conn.command("mm3", 'UID MOVE 99 "Archive"')
        self.assertTrue(lines[-1].startswith("mm3 OK"))
        self.assertFalse(any("COPYUID" in line for line in lines))

    def test_move_onto_the_open_mailbox_leaves_one_message(self):
        # `target is source` is the case where there is nobody to announce to:
        # the connection that moved the message is the one that has it open.
        self.deliver()
        self.conn.command("ms1", "SELECT INBOX")
        self.assertTrue(self.conn.command("ms2", 'UID MOVE 1 "INBOX"')[-1].startswith("ms2 OK"))
        self.assertEqual(len(self.relay.inbox(self.address).messages), 1)

    def test_a_flag_announcement_for_a_message_that_left_is_dropped(self):
        # A move on another connection can take the message out of the mailbox
        # between the flag change and the announcement. There is nothing to
        # report about a message that is no longer there, and it must not raise.
        account = self.relay.store.account(self.address, self.password)
        mailbox = account.mailbox("INBOX")
        handler = object.__new__(fake_relay.ImapHandler)
        handler.server = self.relay.imap
        handler.account = account
        handler.selected = mailbox
        handler.idling = False
        written = []
        handler.send = written.append
        handler.announce(mailbox, "flags", fake_relay.Message(1, b"Subject: gone\r\n\r\n\r\n", set()))
        self.assertEqual(written, [])

    def test_a_connection_that_enters_idle_is_told_the_count(self):
        # The case that stalled a securejoin run: a message arrives while the
        # connection is between commands, so the announcement lands before the
        # client's IDLE, and a client that hands pre-IDLE responses to its
        # unilateral handler (async-imap's `init` does) never sees it. A server
        # tells the session the mailbox's state at the start of the wait, so
        # this asserts what the client must see, not what the relay sent.
        self.conn.command("ie1", "SELECT INBOX")
        self.deliver()
        self.assertEqual(self.conn.read(), "* 1 EXISTS")
        self.conn.send("ie2 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.assertEqual(self.conn.read(), "* 1 EXISTS")
        self.conn.send("DONE")
        self.assertEqual(self.conn.read(), "ie2 OK IDLE terminated")

    def test_entering_idle_again_does_not_repeat_a_count_it_has_seen(self):
        # A count the session was told during the wait is not news the second
        # time: repeating it makes the client end the wait, fetch, and start
        # another one, which is a busy loop rather than an idle. The narrowed
        # multidevice run of 2026-12-29 was 492 announcements of the same
        # "* 1 EXISTS" and 981 IDLE commands inside 120 seconds.
        self.conn.command("ir1", "SELECT INBOX")
        self.deliver()
        self.assertEqual(self.conn.read(), "* 1 EXISTS")
        self.conn.send("ir2 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.assertEqual(self.conn.read(), "* 1 EXISTS")
        self.conn.send("DONE")
        self.assertEqual(self.conn.read(), "ir2 OK IDLE terminated")
        self.conn.send("ir3 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.conn.send("DONE")
        self.assertEqual(self.conn.read(), "ir3 OK IDLE terminated")

    def test_entering_idle_with_an_empty_mailbox_sends_no_exists(self):
        # There is no state to report, so there is nothing to repeat either: the
        # next line after the continuation is the end of the idle.
        self.conn.command("iz1", "SELECT INBOX")
        self.conn.send("iz2 IDLE")
        self.assertEqual(self.conn.read(), "+ idling")
        self.conn.send("DONE")
        self.assertEqual(self.conn.read(), "iz2 OK IDLE terminated")

    def test_a_session_that_ends_stops_being_a_watcher(self):
        # The watcher list is what a delivery walks. A session that stays in it
        # after its socket is closed is written to, the write fails, and the log
        # counts it as a delivery the client never received.
        #
        # `finish` is called here rather than by closing a socket and waiting:
        # it runs on the connection's own thread when that thread notices the
        # socket is gone, so a socket-level test would have to sleep and hope,
        # and the list is correct the moment the call returns.
        account = self.relay.store.account(self.address, self.password)
        handler = object.__new__(fake_relay.ImapHandler)
        handler.server = self.relay.imap
        handler.account = account
        handler.idling = True
        handler.wfile = io.BytesIO()
        handler.rfile = io.BytesIO()
        self.relay.store.watch(self.address, handler)
        self.assertIn(handler, self.relay.store.watchers[self.address])
        handler.finish()
        self.assertNotIn(handler, self.relay.store.watchers[self.address])

    def test_a_move_tells_another_connection_that_the_mailbox_grew(self):
        # A client idling on a mailbox hears about new mail from SMTP and used
        # to hear nothing about a message that arrived by MOVE.
        self.conn.command("mx1", "CREATE Archive")
        other = self.other_connection("Archive")
        self.deliver()
        self.conn.command("mx2", "SELECT INBOX")
        self.conn.command("mx3", 'UID MOVE 1 "Archive"')
        self.assertEqual(other.read(), "* 1 EXISTS")

    def test_an_append_tells_another_connection_that_the_mailbox_grew(self):
        # Same for APPEND: a message put into a mailbox by APPEND is announced
        # to the other connections watching it, and not to the one that
        # appended it, which already knows.
        other = self.other_connection("INBOX")
        message = "Subject: appended\r\n\r\nbody\r\n"
        self.conn.send(f"ap1 APPEND INBOX {{{len(message)}}}")
        self.assertIn("+", self.conn.read())
        self.conn.send(message)
        self.assertTrue(self.conn.read().startswith("ap1 OK"))
        self.assertEqual(other.read(), "* 1 EXISTS")

    def test_a_flag_change_reaches_another_connection(self):
        # Same for a flag: the other device's copy of the mailbox is stale until
        # the server reports the change.
        self.deliver()
        other = self.other_connection("INBOX")
        self.conn.command("fx1", "SELECT INBOX")
        self.conn.command("fx2", "STORE 1 +FLAGS (\\Seen)")
        line = other.read()
        self.assertIn("* 1 FETCH", line)
        self.assertIn("\\Seen", line)

    def test_expunge_keeps_the_messages_that_are_not_deleted(self):
        self.deliver("keep")
        self.deliver("drop")
        self.conn.command("e1", "SELECT INBOX")
        self.conn.command("e2", "STORE 2 +FLAGS (\\Deleted)")
        self.assertTrue(self.conn.command("e3", "EXPUNGE")[-1].startswith("e3 OK"))
        remaining = [m.raw for m in self.relay.inbox(self.address).messages]
        self.assertEqual(len(remaining), 1)
        self.assertIn(b"keep", remaining[0])

    def test_metadata_is_answered_with_what_the_relay_holds(self):
        """A client that asks chatmail for the shared entries gets the ones this
        relay has, and absence rather than an error for the ones it does not: the
        iroh relay it publishes is part of how "add a second device" works, and
        refusing the command outright left the client with an error where the
        truth is that this relay publishes none (2026-12-29)."""
        self.conn.command("d0", "SELECT INBOX")
        reply = self.conn.command(
            "d2",
            'GETMETADATA "" (/shared/admin /shared/comment /shared/vendor/deltachat/irohrelay)',
        )
        joined = " ".join(reply)
        self.assertIn("* METADATA", joined)
        self.assertIn("/shared/admin", joined)
        self.assertIn("/shared/comment", joined)
        # absent, because this relay publishes no iroh relay - not an error, and not
        # an empty value that would read as one it publishes
        self.assertNotIn("irohrelay", joined)
        self.assertTrue(reply[-1].startswith("d2 OK"))

    def test_writing_the_account_metadata_is_refused_with_a_reason(self):
        self.conn.command("d0", "SELECT INBOX")
        self.assertIn(
            "NOPERM",
            self.conn.command("d1", 'SETMETADATA INBOX (/shared/comment "hi")')[0],
        )

    def test_idle_reports_new_mail_until_done(self):
        self.conn.command("i0", "SELECT INBOX")
        self.conn.send("i1 IDLE")
        self.assertIn("+", self.conn.read())
        self.deliver("while idle")
        seen = self.conn.read()
        self.assertIn("EXISTS", seen)
        self.conn.send("DONE")
        self.assertTrue(self.conn.read().startswith("i1 OK"))

    def test_login_needs_two_arguments(self):
        conn = Connection(self.relay.imap_port)
        try:
            lines = conn.command("w1", "LOGIN onlyone")
            self.assertIn("BAD LOGIN needs user and password", lines[0])
        finally:
            conn.close()

    def test_status_needs_items(self):
        lines = self.conn.command("w2", "STATUS INBOX")
        self.assertIn("BAD STATUS needs a mailbox and items", lines[0])

    def test_mailbox_commands_need_a_login_first(self):
        conn = Connection(self.relay.imap_port)
        try:
            for tag, command in (
                ("w3", "CREATE Drafts"),
                ("w4", "DELETE Drafts"),
                ("w5", "SELECT INBOX"),
                ("w6", "EXAMINE INBOX"),
                ("w7", "STATUS INBOX (MESSAGES)"),
            ):
                lines = conn.command(tag, command)
                self.assertIn("NO not authenticated", lines[0], command)
        finally:
            conn.close()

    def test_fetch_needs_a_sequence_and_items(self):
        self.conn.command("w8", "SELECT INBOX")
        self.assertIn("BAD FETCH needs a sequence and items", self.conn.command("w9", "FETCH")[0])

    def test_uid_needs_a_command(self):
        self.conn.command("wa", "SELECT INBOX")
        self.assertIn("BAD UID needs a command", self.conn.command("wb", "UID")[0])

    def test_uid_with_an_unsupported_command_is_refused(self):
        self.conn.command("wc", "SELECT INBOX")
        self.assertIn("BAD unsupported UID", self.conn.command("wd", "UID BOGUS 1")[0])

    def test_fetch_without_parentheses_is_accepted(self):
        self.deliver("bare")
        self.conn.command("we", "SELECT INBOX")
        lines = self.conn.command("wf", "FETCH 1 BODY[]")
        self.assertTrue(lines[-1].startswith("wf OK"))

    def test_fetch_understands_star_and_ranges(self):
        self.deliver("one")
        self.deliver("two")
        self.conn.command("wg", "SELECT INBOX")
        for sequence in ("*", "1:*", "1:2", ":"):
            lines = self.conn.command("wh", f"FETCH {sequence} (FLAGS)")
            self.assertTrue(lines[-1].startswith("wh OK"), sequence)

    def test_uid_fetch_understands_star_and_ranges(self):
        self.deliver("one")
        self.deliver("two")
        self.conn.command("wi", "SELECT INBOX")
        for sequence in ("*", "1:*", "1:2", "2"):
            lines = self.conn.command("wj", f"UID FETCH {sequence} (FLAGS)")
            self.assertTrue(lines[-1].startswith("wj OK"), sequence)

    def test_fetch_reports_an_internal_date(self):
        self.deliver("dated")
        self.conn.command("wk", "SELECT INBOX")
        lines = self.conn.command("wl", "FETCH 1 (INTERNALDATE)")
        self.assertTrue(any("INTERNALDATE" in line for line in lines))

    def test_uid_fetch_needs_a_sequence_and_items(self):
        self.conn.command("x1", "SELECT INBOX")
        self.assertIn("BAD UID FETCH needs a sequence and items", self.conn.command("x2", "UID FETCH")[0])

    def test_store_needs_a_sequence_a_mode_and_flags(self):
        self.conn.command("x3", "SELECT INBOX")
        self.assertIn("BAD STORE needs", self.conn.command("x4", "STORE 1 FLAGS")[0])

    def test_uid_store_needs_a_sequence_a_mode_and_flags(self):
        self.conn.command("x5", "SELECT INBOX")
        self.assertIn("BAD UID STORE needs", self.conn.command("x6", "UID STORE 1 FLAGS")[0])

    def test_uid_store_sets_and_clears_flags(self):
        self.deliver()
        self.conn.command("x7", "SELECT INBOX")
        self.assertTrue(self.conn.command("x8", "UID STORE 1 +FLAGS.SILENT (\\Seen)")[-1].startswith("x8 OK"))
        self.assertEqual(self.relay.inbox(self.address).messages[0].flags, {"\\Seen"})
        self.assertTrue(self.conn.command("x9", "UID STORE 1 -FLAGS (\\Seen)")[-1].startswith("x9 OK"))
        self.assertTrue(self.conn.command("xa", "UID STORE 1 FLAGS (\\Deleted)")[-1].startswith("xa OK"))
        self.assertEqual(self.relay.inbox(self.address).messages[0].flags, {"\\Deleted"})

    def test_store_silent_sends_no_untagged_response(self):
        self.deliver()
        self.conn.command("xb", "SELECT INBOX")
        lines = self.conn.command("xc", "STORE 1 +FLAGS.SILENT (\\Seen)")
        self.assertFalse(any("FETCH" in line for line in lines))

    def test_uid_search_and_uid_sort_answer(self):
        self.deliver("searchme")
        self.conn.command("xd", "SELECT INBOX")
        self.assertIn("* SEARCH", self.conn.command("xe", "UID SEARCH ALL")[0])
        self.assertIn("* SORT", self.conn.command("xf", "UID SORT (DATE) UTF-8 ALL")[0])

    def test_search_understands_seen_and_unseen(self):
        self.deliver()
        self.conn.command("xg", "SELECT INBOX")
        self.assertIn("* SEARCH 1", self.conn.command("xh", "SEARCH UNSEEN")[0])
        self.assertIn("* SEARCH", self.conn.command("xi", "SEARCH SEEN")[0])

    def test_search_understands_a_header(self):
        self.deliver("subject line")
        self.conn.command("xj", "SELECT INBOX")
        self.assertIn("* SEARCH 1", self.conn.command("xk", 'SEARCH HEADER SUBJECT "subject"')[0])
        self.assertIn("* SEARCH", self.conn.command("xl", 'SEARCH HEADER SUBJECT "nothing"')[0])

    def test_append_without_a_literal_is_refused(self):
        self.assertIn("BAD APPEND needs", self.conn.command("xm", "APPEND INBOX")[0])

    def test_a_command_needing_a_selection_is_refused_before_one(self):
        conn = Connection(self.relay.imap_port)
        try:
            conn.command("y1", f'LOGIN "{self.address}" "{self.password}"')
            for tag, command in (
                ("y2", "UID FETCH 1 (FLAGS)"),
                ("y3", "STORE 1 +FLAGS (\\Seen)"),
                ("y4", "UID STORE 1 +FLAGS (\\Seen)"),
                ("y5", "SEARCH ALL"),
                ("y6", "UID SEARCH ALL"),
                ("y7", "SORT (DATE) UTF-8 ALL"),
                ("y8", "UID SORT (DATE) UTF-8 ALL"),
                ("y9", "IDLE"),
            ):
                lines = conn.command(tag, command)
                self.assertIn("NO", lines[0], command)
        finally:
            conn.close()


    def test_move_and_expunge_and_lsub_need_a_login_first(self):
        conn = Connection(self.relay.imap_port)
        try:
            for tag, command in (
                ("z1", 'MOVE 1 "Drafts"'),
                ("z2", "EXPUNGE"),
                ("z3", 'LSUB "" "*"'),
                ("z10", "APPEND INBOX {5}"),
            ):
                lines = conn.command(tag, command)
                self.assertIn("NO not authenticated", lines[0], command)
        finally:
            conn.close()

    def test_a_status_item_the_relay_does_not_know_is_left_out(self):
        lines = self.conn.command("z4", "STATUS INBOX (MESSAGES BOGUS)")
        self.assertIn("MESSAGES", lines[0])
        self.assertNotIn("BOGUS", lines[0])

    def test_close_without_a_selection_is_accepted(self):
        conn = Connection(self.relay.imap_port)
        try:
            conn.command("z5", f'LOGIN "{self.address}" "{self.password}"')
            self.assertTrue(conn.command("z6", "CLOSE")[-1].startswith("z6 OK"))
        finally:
            conn.close()

    def test_a_sequence_set_names_every_part_it_lists(self):
        # The client sends sets like "2,4" and "1:3,5"; a relay that only reads
        # a single number or a single range answers nothing and the client
        # reports "Missed UID 2 in the server response".
        for text in ("one", "two", "three"):
            self.deliver(text)
        self.conn.command("q1", "SELECT INBOX")
        lines = self.conn.command("q2", "FETCH 1,3 (UID)")
        self.assertTrue(any("* 1 FETCH" in line for line in lines), lines)
        self.assertTrue(any("* 3 FETCH" in line for line in lines), lines)
        self.assertFalse(any("* 2 FETCH" in line for line in lines), lines)
        lines = self.conn.command("q3", "UID FETCH 2,4 (FLAGS)")
        self.assertTrue(any("UID 2" in line for line in lines), lines)
        lines = self.conn.command("q4", "UID FETCH 1:2,3 (FLAGS)")
        self.assertEqual(sum(1 for line in lines if "FETCH" in line and line.startswith("* ")), 3)

    def test_a_reversed_range_and_a_star_name_the_same_messages(self):
        for text in ("one", "two", "three"):
            self.deliver(text)
        self.conn.command("q5", "SELECT INBOX")
        lines = self.conn.command("q6", "FETCH 3:1 (UID)")
        self.assertEqual(sum(1 for line in lines if line.startswith("* ") and "FETCH" in line), 3)
        lines = self.conn.command("q7", "UID FETCH * (FLAGS)")
        self.assertEqual(sum(1 for line in lines if line.startswith("* ") and "FETCH" in line), 1)

    def test_an_empty_part_of_a_sequence_set_names_nothing(self):
        # "1,,3" is malformed, but a client can send it, and the empty part must
        # not shift the parts around it.
        for text in ("one", "two", "three"):
            self.deliver(text)
        self.conn.command("qe", "SELECT INBOX")
        lines = self.conn.command("qf", "FETCH 1,,3 (UID)")
        self.assertTrue(any("* 1 FETCH" in line for line in lines), lines)
        self.assertTrue(any("* 3 FETCH" in line for line in lines), lines)
        self.assertFalse(any("* 2 FETCH" in line for line in lines), lines)

    def test_a_sequence_that_is_not_a_number_finds_nothing(self):
        self.deliver()
        self.conn.command("z7", "SELECT INBOX")
        lines = self.conn.command("z8", "FETCH abc (FLAGS)")
        self.assertFalse(any(line.startswith("* 1 FETCH") for line in lines))
        self.assertTrue(lines[-1].startswith("z8 OK"))
        self.assertTrue(self.conn.command("z9", "UID FETCH abc (FLAGS)")[-1].startswith("z9 OK"))

    def test_a_search_criterion_the_relay_does_not_interpret_lists_everything(self):
        self.deliver()
        self.conn.command("za", "SELECT INBOX")
        self.assertIn("* SEARCH 1", self.conn.command("zb", "SEARCH TEXT hello")[0])

    def test_move_without_a_uid_moves_by_sequence(self):
        self.deliver()
        self.conn.command("zc", "SELECT INBOX")
        self.conn.command("zd", "CREATE Archive")
        self.assertTrue(self.conn.command("ze", 'MOVE 1 "Archive"')[-1].startswith("ze OK"))
        self.assertEqual(self.relay.inbox(self.address).messages, [])

    def test_move_without_a_sequence_is_refused(self):
        self.conn.command("zf", "SELECT INBOX")
        self.assertIn("BAD MOVE needs", self.conn.command("zg", "MOVE")[0])

    def test_a_delivery_can_be_delayed_for_a_timing_experiment(self):
        with mock.patch.dict(os.environ, {"FAKE_RELAY_DELAY_MS": "60"}):
            start = time.monotonic()
            self.deliver("delayed")
            elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.06)
        self.assertEqual(len(self.relay.inbox(self.address).messages), 1)

    def test_the_delay_separates_the_two_recipients_of_one_message(self):
        # A real relay queues one delivery per recipient, so two mailboxes of one
        # message do not become visible in the same instant. The delay is applied
        # per recipient for that reason: with it, this is the experiment that
        # tells whether core's "download once" depends on that separation.
        first, _ = self.relay.new_account()
        second, _ = self.relay.new_account()
        with mock.patch.dict(os.environ, {"FAKE_RELAY_DELAY_MS": "60"}):
            start = time.monotonic()
            self.relay.store.deliver(b"Subject: two\r\n\r\nbody\r\n", [first, second])
            elapsed = time.monotonic() - start
        # Two recipients, two queue entries: twice the delay, not once.
        self.assertGreaterEqual(elapsed, 0.12)
        self.assertEqual(len(self.relay.inbox(first).messages), 1)
        self.assertEqual(len(self.relay.inbox(second).messages), 1)

    def test_a_delivery_to_an_address_the_relay_does_not_hold_is_dropped(self):
        self.relay.store.deliver(b"Subject: x\r\n\r\nbody\r\n", ["nobody@_relay.test"])
        self.assertIsNone(self.relay.store.deliveries.get("nobody@_relay.test"))

    def test_a_notification_that_cannot_be_sent_is_ignored(self):
        # The session was closed at the other end: the write fails, and that
        # must not travel back into whoever delivered the message.
        handler = object.__new__(fake_relay.ImapHandler)
        handler.account = None
        handler.server = self.relay.imap
        handler.selected = self.relay.store.account(self.address, self.password).mailbox("INBOX")
        handler.idling = False

        def send(_data):
            raise OSError("connection reset by peer")

        handler.send = send
        handler.notify_exists(handler.selected)


class VerboseLogTest(unittest.TestCase):
    def test_the_log_tags_each_connection_with_its_account(self):
        relay = fake_relay.Relay(domain=DOMAIN)
        relay.start()
        try:
            with mock.patch.dict(os.environ, {"FAKE_RELAY_VERBOSE": "1"}):
                conn = Connection(relay.imap_port)
                address, password = relay.new_account()
                with mock.patch("builtins.print") as printed:
                    conn.command("a1", f'LOGIN "{address}" "{password}"')
                    conn.command("a2", "CAPABILITY")
                second = Connection(relay.imap_port)
                second.close()
                conn.close()
        finally:
            relay.stop()
        lines = [call.args[0] for call in printed.call_args_list if call.args]
        self.assertTrue(any("LOGIN" in line for line in lines))
        self.assertTrue(any(address in line for line in lines))
        self.assertTrue(any(line.startswith("IMAP[") for line in lines))
        tags = {line.split("]")[0] for line in lines if line.startswith("IMAP[")}
        self.assertGreaterEqual(len(tags), 2, "two connections must have two tags")


class SmtpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain=DOMAIN)
        cls.relay.start()

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def connect(self):
        conn = Connection(self.relay.smtp_port, smtp=True)
        self.assertIn("220", conn.greeting)
        return conn

    def authenticate(self, conn, address, password):
        import base64

        token = base64.b64encode(f"\0{address}\0{password}".encode()).decode()
        conn.send(f"AUTH PLAIN {token}")
        return conn.read()

    def test_a_message_is_accepted_and_delivered(self):
        sender, sender_password = self.relay.new_account()
        address, _ = self.relay.new_account()
        conn = self.connect()
        conn.send("EHLO test")
        self.assertIn("250", conn.read())
        conn.read()
        conn.read()
        conn.read()
        self.assertIn("235", self.authenticate(conn, sender, sender_password))
        conn.send(f"MAIL FROM:<{sender}>")
        self.assertIn("250", conn.read())
        conn.send(f"RCPT TO:<{address}>")
        self.assertIn("250", conn.read())
        conn.send("DATA")
        self.assertIn("354", conn.read())
        conn.send("Subject: hi\r\n\r\nbody\r\n.")
        self.assertIn("250", conn.read())
        conn.send("QUIT")
        self.assertIn("221", conn.read())
        conn.close()
        self.assertEqual(len(self.relay.inbox(address).messages), 1)

    def test_auth_login_asks_for_both_parts(self):
        import base64

        address, password = self.relay.new_account()
        conn = self.connect()
        conn.send("AUTH LOGIN")
        self.assertIn("334", conn.read())
        conn.send(base64.b64encode(address.encode()).decode())
        self.assertIn("334", conn.read())
        conn.send(base64.b64encode(password.encode()).decode())
        self.assertIn("235", conn.read())
        conn.close()

    def test_wrong_credentials_are_refused(self):
        import base64

        address, _ = self.relay.new_account()
        conn = self.connect()
        token = base64.b64encode(f"\0{address}\0wrong".encode()).decode()
        conn.send(f"AUTH PLAIN {token}")
        self.assertIn("535", conn.read())
        conn.close()

    def test_an_unknown_login_is_created_like_an_imap_one(self):
        import base64

        address, password = self.relay.new_account()
        conn = self.connect()
        self.assertIn("235", self.authenticate(conn, address, password))
        conn.close()

    def test_sending_as_another_account_is_refused(self):
        sender, sender_password = self.relay.new_account()
        other, _ = self.relay.new_account()
        conn = self.connect()
        self.authenticate(conn, sender, sender_password)
        conn.send(f"MAIL FROM:<{other}>")
        self.assertIn("550", conn.read())
        conn.close()

    def test_a_recipient_without_angle_brackets_is_still_accepted(self):
        sender, sender_password = self.relay.new_account()
        conn = self.connect()
        self.authenticate(conn, sender, sender_password)
        conn.send(f"MAIL FROM:<{sender}>")
        conn.read()
        conn.send("RCPT TO: nobody-in-particular")
        self.assertIn("250", conn.read())
        conn.close()

    def test_reset_and_an_unknown_command_are_accepted(self):
        conn = self.connect()
        conn.send("RSET")
        self.assertIn("250", conn.read())
        conn.send("WHAT")
        self.assertIn("250", conn.read())
        conn.close()

    def test_a_dot_stuffed_line_is_unescaped(self):
        sender, sender_password = self.relay.new_account()
        address, _ = self.relay.new_account()
        conn = self.connect()
        self.authenticate(conn, sender, sender_password)
        conn.send(f"MAIL FROM:<{sender}>")
        conn.read()
        conn.send(f"RCPT TO:<{address}>")
        conn.read()
        conn.send("DATA")
        conn.read()
        conn.send("Subject: dots\r\n\r\n..leading dot\r\n.")
        self.assertIn("250", conn.read())
        conn.close()
        body = self.relay.inbox(address).messages[0].raw
        self.assertIn(b".leading dot", body)


    def test_auth_plain_without_an_initial_response_asks_for_it(self):
        import base64

        address, password = self.relay.new_account()
        conn = self.connect()
        conn.send("AUTH PLAIN")
        self.assertIn("334", conn.read())
        conn.send(base64.b64encode(f"\0{address}\0{password}".encode()).decode())
        self.assertIn("235", conn.read())
        conn.close()

    def test_a_token_that_is_not_base64_is_refused(self):
        conn = self.connect()
        conn.send("AUTH PLAIN a")
        self.assertIn("535", conn.read())
        conn.close()

    def test_a_login_the_relay_has_never_seen_is_created_at_first_login(self):
        # What a chatmail relay does, and what core's `dcaccount:<domain>` path
        # depends on: it generates an address and a password itself
        # (`src/autorelay.rs:261`) and logs in, never asking the account endpoint
        # for one. A relay that refused these would refuse every account the
        # suites make.
        import base64

        address = "never-seen-before@_relay.test"
        password = "a-long-enough-password"
        conn = self.connect()
        token = base64.b64encode(f"\0{address}\0{password}".encode()).decode()
        conn.send(f"AUTH PLAIN {token}")
        self.assertIn("235", conn.read())
        conn.close()
        self.assertIn(address, self.relay.store.accounts)

    def test_a_first_login_with_a_short_password_is_refused(self):
        # `TestOnlineConfigureFails::test_invalid_password` configures a fresh
        # address with the password `123` and waits for the configure to fail. A
        # relay that creates the account lets core's configure succeed, and the
        # test then waits forever for a progress stage a successful configure
        # never reports - which is where run 52073492867 stopped.
        import base64

        address = "short-password@_relay.test"
        conn = self.connect()
        token = base64.b64encode(f"\0{address}\0123".encode()).decode()
        conn.send(f"AUTH PLAIN {token}")
        self.assertIn("535", conn.read())
        conn.close()
        self.assertNotIn(address, self.relay.store.accounts)

    def test_a_first_login_with_an_address_that_could_not_exist_is_refused(self):
        # `test_invalid_user` puts a `$` in front of the address, and a login with
        # no address at all or no domain has nothing to create.
        import base64

        for address in ("$ci-7pdv5c@_relay.test", "@_relay.test", "nodomain"):
            with self.subTest(address=address):
                conn = self.connect()
                token = base64.b64encode(f"\0{address}\0a-long-enough-password".encode()).decode()
                conn.send(f"AUTH PLAIN {token}")
                self.assertIn("535", conn.read())
                conn.close()
                self.assertNotIn(address, self.relay.store.accounts)

    def test_a_login_ignores_the_case_of_the_address(self):
        # `test_lowercase_address` configures an existing account with its
        # address uppercased, and a real relay accepts that.
        address, password = self.relay.new_account()
        conn = self.connect()
        token = base64.b64encode(f"\0{address.upper()}\0{password}".encode()).decode()
        conn.send(f"AUTH PLAIN {token}")
        self.assertIn("235", conn.read())
        conn.close()

    def test_the_smtp_log_names_the_connection_and_each_command(self):
        with mock.patch.dict(os.environ, {"FAKE_RELAY_VERBOSE": "1"}), \
                mock.patch("builtins.print") as printed:
            conn = self.connect()
            conn.send("EHLO test")
            for _ in range(4):
                conn.read()
            conn.close()
        lines = [call.args[0] for call in printed.call_args_list if call.args]
        self.assertTrue(any(line.startswith("SMTP[") and "connection" in line for line in lines))
        self.assertTrue(any(line.startswith("SMTP <<") for line in lines))


class AccountEndpointTest(unittest.TestCase):
    """The HTTPS endpoint, which serves accounts, autoconfig and the counts."""

    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain=DOMAIN)
        cls.relay.start(https_port=0)

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def context(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    def test_a_request_too_large_to_be_one_is_dropped(self):
        with socket.create_connection(("127.0.0.1", self.relay.https_port), timeout=10) as raw:
            with self.context().wrap_socket(raw) as tls:
                tls.sendall(b"POST /new HTTP/1.1\r\nX: " + b"a" * 70000)
                tls.settimeout(10)
                self.assertEqual(tls.recv(4096), b"")

    def test_the_request_line_is_logged_when_the_relay_is_verbose(self):
        with mock.patch.dict(os.environ, {"FAKE_RELAY_VERBOSE": "1"}), \
                mock.patch("builtins.print") as printed:
            url = f"https://127.0.0.1:{self.relay.https_port}/"
            with urllib.request.urlopen(url, timeout=10, context=self.context()) as response:
                response.read()
        lines = [call.args[0] for call in printed.call_args_list if call.args]
        self.assertTrue(any(line.startswith("HTTPS <<") for line in lines))


class CertificateReuseTest(unittest.TestCase):
    def test_a_relay_that_already_made_its_certificate_keeps_it(self):
        relay = fake_relay.Relay(domain=DOMAIN)
        relay.make_certificate()
        context = relay.context
        relay.start()
        try:
            self.assertIs(relay.context, context)
        finally:
            relay.stop()


class StartTls(unittest.TestCase):
    """The relay on 143 and 587, the ports core's own autoconfig asks for.

    A real chatmail relay answers on all four ports: 993 and 465 with TLS from
    the first byte, and 143 and 587 in plaintext until the client sends
    STARTTLS. Core's autoconfig will not send a password over a plaintext
    connection, so a relay with only the TLS ports is a relay core cannot find -
    which is what made `test_configure_starttls` report "Could not find your
    mail server" instead of testing the path it exists to test.
    """

    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain=DOMAIN)
        cls.relay.start(imap_starttls_port=0, smtp_starttls_port=0)

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def plaintext(self, port):
        """A plaintext connection and its reader, for the STARTTLS ports."""
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        return sock, sock.makefile("rb")

    def upgrade(self, sock):
        """Wrap the client end the way a client does after the go-ahead."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        wrapped = context.wrap_socket(sock, server_hostname=DOMAIN)
        return wrapped, wrapped.makefile("rb")

    def test_imap_offers_starttls_and_takes_it(self):
        sock, reader = self.plaintext(self.relay.imap_starttls_port)
        self.addCleanup(sock.close)
        self.assertEqual(reader.readline().decode().strip(), "* OK fake relay ready")
        sock.sendall(b"a1 CAPABILITY\r\n")
        lines = []
        while True:
            line = reader.readline().decode().strip()
            lines.append(line)
            if line.startswith("a1 "):
                break
        self.assertIn("STARTTLS", lines[0])

        sock.sendall(b"a2 STARTTLS\r\n")
        self.assertEqual(reader.readline().decode().strip(), "a2 OK begin TLS negotiation")

        sock, reader = self.upgrade(sock)
        address, password = self.relay.new_account()
        sock.sendall(b"a3 CAPABILITY\r\n")
        lines = []
        while True:
            line = reader.readline().decode().strip()
            lines.append(line)
            if line.startswith("a3 "):
                break
        self.assertNotIn("STARTTLS", lines[0])

        sock.sendall(('a4 LOGIN "%s" "%s"\r\n' % (address, password)).encode())
        self.assertTrue(reader.readline().decode().startswith("a4 OK"))
        sock.sendall(b"a5 LOGOUT\r\n")
        self.assertTrue(reader.readline().decode().startswith("* BYE"))
        sock.close()

    def test_imap_refuses_starttls_when_it_is_already_on(self):
        conn = Connection(self.relay.imap_port)
        self.addCleanup(conn.close)
        lines = conn.command("s1", "STARTTLS")
        self.assertIn("BAD already using TLS", lines[-1])

    def test_smtp_offers_starttls_and_takes_it(self):
        sock, reader = self.plaintext(self.relay.smtp_starttls_port)
        self.addCleanup(sock.close)
        self.assertTrue(reader.readline().decode().startswith("220 "))
        sock.sendall(b"EHLO tester\r\n")
        lines = []
        while True:
            line = reader.readline().decode().strip()
            lines.append(line)
            if line.startswith("250 "):
                break
        self.assertTrue(any(line == "250-STARTTLS" for line in lines))

        sock.sendall(b"STARTTLS\r\n")
        self.assertEqual(reader.readline().decode().strip(), "220 2.0.0 ready to start TLS")

        sock, reader = self.upgrade(sock)
        sock.sendall(b"EHLO tester\r\n")
        lines = []
        while True:
            line = reader.readline().decode().strip()
            lines.append(line)
            if line.startswith("250 "):
                break
        self.assertFalse(any(line == "250-STARTTLS" for line in lines))

        address, password = self.relay.new_account()
        credentials = base64.b64encode(b"\0%s\0%s" % (address.encode(), password.encode())).decode()
        sock.sendall(("AUTH PLAIN %s\r\n" % credentials).encode())
        self.assertTrue(reader.readline().decode().startswith("235 "))
        sock.sendall(("MAIL FROM:<%s>\r\n" % address).encode())
        self.assertTrue(reader.readline().decode().startswith("250 "))
        sock.sendall(b"QUIT\r\n")
        self.assertTrue(reader.readline().decode().startswith("221 "))
        sock.close()

    def test_smtp_refuses_starttls_when_it_is_already_on(self):
        conn = Connection(self.relay.smtp_port, smtp=True)
        self.addCleanup(conn.close)
        conn.send("EHLO tester")
        lines = []
        while True:
            line = conn.read()
            lines.append(line)
            if line.startswith("250 "):
                break
        self.assertFalse(any(line == "250-STARTTLS" for line in lines))
        conn.send("STARTTLS")
        self.assertIn("503 5.5.1 already using TLS", conn.read())


class RequestHeadTests(unittest.TestCase):
    """The account endpoint's own read loop, without a socket under it.

    A connection that closes mid-request reaches the handler's EOF arm or a
    reset depending on the platform, so the arm is covered here with a transport
    that simply ends: the handler returns instead of writing a response or
    holding the connection open.
    """

    def test_a_request_head_that_ends_early_returns(self):
        class Transport:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            def recv(self, size):
                return self.chunks.pop(0) if self.chunks else b""

        class Server:
            relay = mock.Mock()

        transport = Transport([b"GET /mail/config-v1.1.xml HTTP/1.1\r\nHost: x"])
        fake_relay.NewAccountHandler(transport, ("127.0.0.1", 0), Server())


class Multiplexed443(unittest.TestCase):
    """Port 443 answers the account endpoint, IMAP and SMTP on one socket.

    chatmail serves all three there, and `test_configure_alternative_port` sets
    both the IMAP and the SMTP port to 443 and expects a configured account. A
    relay that answers only HTTP on 443 leaves core speaking IMAP to an HTTP
    server until the test times out.
    """

    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain=DOMAIN)
        cls.relay.start(mux_port=0)

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def tls(self, alpn=None):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        if alpn:
            context.set_alpn_protocols([alpn])
        sock = context.wrap_socket(
            socket.create_connection(("127.0.0.1", self.relay.mux_port), timeout=10),
            server_hostname=DOMAIN,
        )
        return sock, sock.makefile("rb")

    def test_an_imap_client_is_routed_by_alpn_and_can_log_in(self):
        # Core asks for `imap` on a non-standard IMAP port, which is how the
        # multiplexer knows before the greeting what it is talking to.
        sock, reader = self.tls("imap")
        self.addCleanup(sock.close)
        self.assertEqual(sock.selected_alpn_protocol(), "imap")
        self.assertEqual(reader.readline().decode().strip(), "* OK fake relay ready")
        address, password = self.relay.new_account()
        sock.sendall(('a1 LOGIN "%s" "%s"\r\n' % (address, password)).encode())
        self.assertTrue(reader.readline().decode().startswith("a1 OK"))
        sock.sendall(b"a2 LOGOUT\r\n")
        self.assertTrue(reader.readline().decode().startswith("* BYE"))
        sock.close()

    def test_an_smtp_client_is_routed_by_alpn_and_can_send(self):
        # The greeting is the whole point: core's SMTP client reads it before it
        # sends anything and bails on anything but a `220`
        # (`src/smtp/connect.rs:214`), so an IMAP greeting on this port leaves
        # `test_configure_alternative_port` hanging with progress at 850.
        sock, reader = self.tls("smtp")
        self.addCleanup(sock.close)
        self.assertEqual(sock.selected_alpn_protocol(), "smtp")
        self.assertTrue(reader.readline().decode().startswith("220 "))
        sock.sendall(b"EHLO tester\r\n")
        lines = []
        while True:
            line = reader.readline().decode().strip()
            lines.append(line)
            if line.startswith("250 "):
                break
        # 443 is TLS from the first byte, so STARTTLS is not offered on it.
        self.assertNotIn("250-STARTTLS", lines)
        address, password = self.relay.new_account()
        credentials = base64.b64encode(b"\0%s\0%s" % (address.encode(), password.encode())).decode()
        sock.sendall(("AUTH PLAIN %s\r\n" % credentials).encode())
        self.assertTrue(reader.readline().decode().startswith("235 "))
        sock.sendall(b"QUIT\r\n")
        self.assertTrue(reader.readline().decode().startswith("221 "))
        sock.close()

    def test_a_request_head_that_ends_early_leaves_the_relay_serving(self):
        # Half a request head and then a close: the connection is dropped and the
        # relay goes on answering. What the handler does at that EOF is covered
        # directly by RequestHeadTests below, because whether a close here
        # arrives as a FIN or a reset depends on the platform and on whether the
        # TLS session tickets were read, and a test that only sometimes reaches
        # the arm is worse than none.
        sock, _reader = self.tls()
        self.addCleanup(sock.close)
        sock.sendall(b"GET /mail/config-v1.1.xml HTTP/1.1\r\nHost: x")
        sock.close()
        time.sleep(0.2)
        sock, reader = self.tls()
        self.addCleanup(sock.close)
        sock.sendall(
            b"POST /new HTTP/1.1\r\nHost: " + DOMAIN.encode() + b"\r\nContent-Length: 0\r\n\r\n"
        )
        self.assertIn("200", reader.readline().decode())

    def test_a_client_that_asks_for_no_protocol_is_dropped(self):
        # Nothing to dispatch to and nothing to read: the account endpoint reads
        # a request line and the connection ends instead of hanging a handler on
        # a socket that will never speak.
        sock, _reader = self.tls()
        sock.close()

    def test_an_http_client_still_reaches_the_account_endpoint(self):
        # A client that asks for neither protocol gets the account endpoint,
        # which is what chatmail's nginx does with the connections its ALPN map
        # does not name.
        sock, reader = self.tls()
        self.addCleanup(sock.close)
        sock.sendall(b"POST /new HTTP/1.1\r\nHost: " + DOMAIN.encode() + b"\r\nContent-Length: 0\r\n\r\n")
        head = reader.readline().decode()
        self.assertIn("200", head)
        body = b""
        while True:
            chunk = reader.readline()
            if chunk in (b"\r\n", b""):
                break
        body = reader.read()
        self.assertIn(b"password", body)
        sock.close()


if __name__ == "__main__":
    # At the end of the file, not in the middle: `unittest.main()` collects the
    # classes defined above it, so a guard placed before the last two classes
    # ran 81 tests and silently skipped the STARTTLS and 443 ones.
    unittest.main()
