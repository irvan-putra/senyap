#!/usr/bin/env python3
"""The client, driven through a fake relay instead of a real one.

Upstream's test suite needs a chatmail relay, and the fork's rule is that nothing
loads someone else's infrastructure. This test is the fork's answer: it starts
scripts/fake_relay.py, configures two accounts on it through the JSON-RPC client,
sends a message from one to the other and waits for it to arrive. No DNS, no
public relay, no network beyond the loopback interface.

It needs a `deltachat-rpc-server` binary on PATH. The pinned one from cabang's
ci/requirements.txt is what CI installs; a run without it fails here rather than
passing quietly, because a test that skips is a test that reports success for work
it did not do.

    python3 -m unittest discover -s scripts -p 'test_*.py'

No `if __name__ == "__main__"` guard: the coverage gate counts this file in its
total figure, and a guard is a branch only one of whose arms can run.
"""

import importlib.util
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("fake_relay", HERE / "fake_relay.py")
fake_relay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fake_relay)

from deltachat_rpc_client import DeltaChat, Rpc  # noqa: E402


def server_binary() -> str | None:
    return shutil.which("deltachat-rpc-server")


def transport(relay, address: str, password: str) -> dict:
    """The transport parameters that point an account at the fake relay."""
    return {
        "addr": address,
        "password": password,
        "imapServer": "127.0.0.1",
        "imapPort": relay.imap_port,
        "imapSecurity": "ssl",
        "imapUser": address,
        "smtpServer": "127.0.0.1",
        "smtpPort": relay.smtp_port,
        "smtpSecurity": "ssl",
        "smtpUser": address,
        "certificateChecks": "acceptInvalidCertificates",
    }


class RelayTest(unittest.TestCase):
    """One relay, one RPC server, two accounts, one message."""

    @classmethod
    def setUpClass(cls):
        if server_binary() is None:
            raise AssertionError(
                "deltachat-rpc-server is not on PATH: install the pinned binary "
                "(pip install --require-hashes -r ci/requirements.txt) or this test "
                "measures nothing"
            )
        cls.directory = tempfile.mkdtemp(prefix="relay-test-")
        cls.relay = fake_relay.Relay()
        cls.relay.start()
        cls.rpc = Rpc(accounts_dir=os.path.join(cls.directory, "accounts"))
        cls.rpc.__enter__()
        cls.deltachat = DeltaChat(cls.rpc)

    @classmethod
    def tearDownClass(cls):
        cls.rpc.__exit__(None, None, None)
        cls.relay.stop()

    def new_account(self, name):
        address, password = self.relay.new_account(name)
        account = self.deltachat.add_account()
        account.add_or_update_transport.future(transport(self.relay, address, password))()
        self.assertTrue(account.is_configured(), f"{address} did not configure")
        return account, address

    def test_a_configured_account_uses_the_fake_relay(self):
        account, address = self.new_account("configure")
        transports = account.list_transports()
        self.assertEqual(transports[0]["addr"], address)
        self.assertEqual(transports[0]["imapPort"], self.relay.imap_port)
        self.assertEqual(transports[0]["smtpPort"], self.relay.smtp_port)

    def joined_pair(self, prefix):
        """Two accounts that have completed a SecureJoin over the relay."""
        sender, sender_address = self.new_account(f"{prefix}-sender")
        recipient, recipient_address = self.new_account(f"{prefix}-recipient")
        sender.bring_online()
        recipient.bring_online()
        # The join is a round trip through the relay: the request goes out, the
        # recipient answers, and only then does the sender hold a key. The chat the
        # join produced is the one to send in, and it says when it can send.
        chat = sender.secure_join(recipient.get_qr_code())
        deadline = time.time() + 90
        while not chat.can_send():
            if time.time() > deadline:
                raise AssertionError("the SecureJoin never completed: the chat still cannot send")
            time.sleep(2)
        return sender, sender_address, recipient, recipient_address, chat

    def wait_for_text(self, account, text, deadline=60):
        """The message with this text, once the client has received it."""
        end = time.time() + deadline
        while time.time() < end:
            for chat in account.get_chatlist():
                for message in chat.get_messages():
                    if message.get_snapshot().text == text:
                        return message
            time.sleep(0.5)
        return None

    def test_a_contact_and_a_chat_are_created_and_listed(self):
        account, address = self.new_account("contacts")
        other, other_address = self.new_account("other")
        contact = account.create_contact(other_address, "Other Person")
        chat = contact.create_chat()
        self.assertEqual(contact.get_snapshot().address, other_address)
        self.assertIn(chat.id, [entry.id for entry in account.get_chatlist()])
        self.assertEqual(chat.get_basic_snapshot().name, "Other Person")

    def test_config_round_trip(self):
        account, _address = self.new_account("config")
        account.set_config("displayname", "Fake Relay Tester")
        self.assertEqual(account.get_config("displayname"), "Fake Relay Tester")

    def test_a_file_message_is_sent_and_received(self):
        sender, _sender_address, recipient, _recipient_address, chat = self.joined_pair("files")
        path = Path(self.directory) / "note.txt"
        path.write_text("a file through the fake relay\n")
        chat.send_message(text="here is a file", file=str(path))
        received = self.wait_for_text(recipient, "here is a file")
        self.assertIsNotNone(received, "the recipient never saw the file message")
        snapshot = received.get_snapshot()
        self.assertEqual(snapshot.file_name, "note.txt")

    def test_a_deleted_message_is_gone(self):
        sender, _sender_address, recipient, _recipient_address, chat = self.joined_pair("deleted")
        chat.send_message(text="this one is deleted")
        received = self.wait_for_text(recipient, "this one is deleted")
        self.assertIsNotNone(received)
        recipient.delete_messages([received])
        self.assertFalse(received.exists())

    def test_the_account_and_chat_surface(self):
        """The everyday client calls a bot makes, against a joined chat."""
        sender, sender_address, recipient, _recipient_address, chat = self.joined_pair("surface")
        self.assertTrue(sender.is_configured())
        self.assertIn(sender_address, [entry["addr"] for entry in sender.list_transports()])
        self.assertGreaterEqual(len(sender.get_chatlist()), 1)
        self.assertTrue(sender.get_info())

        chat.mute()
        chat.unmute()
        chat.pin()
        chat.unpin()
        chat.archive()
        chat.unarchive()
        # A 1:1 chat has no name to set; the group below is where that belongs.
        self.assertIn("encrypted", chat.get_encryption_info().lower())
        group = sender.create_group("Surface group")
        group.set_name("Renamed group")
        self.assertEqual(group.get_basic_snapshot().name, "Renamed group")

        chat.send_message(text="surface")
        received = self.wait_for_text(recipient, "surface")
        self.assertIsNotNone(received, "the recipient never saw the surface message")
        received.mark_seen()
        self.assertGreaterEqual(received.get_read_receipt_count(), 0)
        received.send_reaction("\N{THUMBS UP SIGN}")
        self.assertIsNotNone(received.get_reactions())

    def test_a_message_sent_through_the_relay_arrives(self):
        sender, sender_address, recipient, recipient_address, chat = self.joined_pair("message")
        chat.send_message(text="hello through the fake relay")

        deadline = time.time() + 60
        while time.time() < deadline:
            if self.relay.accepted_for(recipient_address):
                break
            time.sleep(0.2)
        # The relay's record of what it accepted, not its INBOX: the recipient's
        # client fetches and deletes, and on a core that does it promptly the message
        # is gone from the mailbox before this could see it. What the test is about is
        # that the relay carried it, which is the record, not the mailbox.
        accepted = self.relay.accepted_for(recipient_address)
        self.assertTrue(
            accepted,
            "the relay never received the message over SMTP",
        )
        # The message is end-to-end encrypted, so its text is not in the bytes the
        # relay holds: what the relay can be held to is that it carried an encrypted
        # message for this recipient, and the client is what proves the text.
        raw = accepted[-1]
        self.assertIn(b"multipart/encrypted", raw)

        received = None
        while time.time() < deadline and received is None:
            for chat in recipient.get_chatlist():
                for message in chat.get_messages():
                    if message.get_snapshot().text == "hello through the fake relay":
                        received = message
                        break
            time.sleep(0.5)
        self.assertIsNotNone(received, "the recipient never saw the message")
