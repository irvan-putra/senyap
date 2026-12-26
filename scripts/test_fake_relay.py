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

    def test_a_message_sent_through_the_relay_arrives(self):
        sender, sender_address = self.new_account("sender")
        recipient, recipient_address = self.new_account("recipient")
        sender.bring_online()
        recipient.bring_online()

        # Chatmail is encrypted-only, so the two accounts establish keys over the
        # relay the way the real clients do: a SecureJoin through the QR code.
        sender.secure_join(recipient.get_qr_code())
        contact = sender.create_contact(recipient_address, "Recipient")
        chat = contact.create_chat()
        # The join is a round trip through the relay: the request goes out, the
        # recipient answers, and only then does the sender hold a key. So the send
        # is retried until the join has landed rather than assumed to be instant.
        deadline_for_join = time.time() + 90
        while True:
            try:
                chat.send_message(text="hello through the fake relay")
                break
            except Exception as error:  # noqa: BLE001 - the join is what is awaited
                if time.time() > deadline_for_join:
                    raise AssertionError(f"the SecureJoin never completed: {error}") from error
                time.sleep(2)

        deadline = time.time() + 60
        while time.time() < deadline:
            if self.relay.inbox(recipient_address).messages:
                break
            time.sleep(0.2)
        self.assertTrue(
            self.relay.inbox(recipient_address).messages,
            "the relay never received the message over SMTP",
        )
        raw = self.relay.inbox(recipient_address).messages[0].raw
        self.assertIn(b"hello through the fake relay", raw)

        account = recipient
        received = None
        while time.time() < deadline and received is None:
            for message_id in account.get_message_ids():
                message = account.get_message_by_id(message_id)
                if message.text == "hello through the fake relay":
                    received = message
                    break
            time.sleep(0.5)
        self.assertIsNotNone(received, "the recipient never saw the message")
