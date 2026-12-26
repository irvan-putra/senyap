"""What a second device ends up with, measured against the relay.

`test_multidevice_sync_chat` hangs waiting for a chatlist event after a clone,
and the question it raises is whether device sync is enabled at all on the two
devices. `should_send_sync_msgs` (`src/config.rs:590`) needs `sync_msgs` and
`bcc_self` on the device that sends, so this asserts both on both devices
after a real clone.

It needs a chatmail relay, so it runs in the job step that starts the fake
relay rather than in the fork's own suite, which has no relay and skips here.
"""

import json
import os
import ssl
import tempfile
import time
import unittest
import urllib.parse
import urllib.request

from deltachat_rpc_client import DeltaChat, Rpc

DOMAIN = os.environ.get("CHATMAIL_DOMAIN")


def address_of(account):
    """The account's own address: in this fork it is on the transport, not in `addr`."""
    transports = account.list_transports()
    assert transports, "the account has no transport, so it was never configured"
    return transports[0]["addr"]


def idling_at(address):
    """Ask the relay how many connections for an address are sitting in IDLE."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    url = f"https://{DOMAIN}/idling?address=" + urllib.parse.quote(address, safe="")
    with urllib.request.urlopen(url, timeout=10, context=context) as response:
        return json.loads(response.read())["idling"]


def delivered_to(address):
    """Ask the relay how many messages it has delivered to an address."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    url = (
        f"https://{DOMAIN}/deliveries?address="
        + urllib.parse.quote(address, safe="")
    )
    with urllib.request.urlopen(url, timeout=10, context=context) as response:
        return json.loads(response.read())["delivered"]


@unittest.skipUnless(DOMAIN, "needs a chatmail relay: set CHATMAIL_DOMAIN")
class SecondDeviceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.rpc = Rpc(accounts_dir=self.directory.name)
        self.rpc.__enter__()
        self.dc = DeltaChat(self.rpc)

    def tearDown(self):
        self.rpc.__exit__(None, None, None)
        self.directory.cleanup()

    def configured_account(self):
        account = self.dc.add_account()
        account.add_transport_from_qr(f"dcaccount:{DOMAIN}")
        account.bring_online()
        self.assertTrue(account.is_configured(), "the QR did not configure the account")
        return account

    def test_a_second_device_gets_device_sync_enabled(self):
        first = self.configured_account()
        self.assertEqual(first.get_config("sync_msgs"), "1")
        self.assertEqual(first.get_config("bcc_self"), "0")

        second = first.clone()
        second.start_io()

        self.assertEqual(first.get_config("sync_msgs"), "1")
        self.assertEqual(second.get_config("sync_msgs"), "1")
        self.assertEqual(first.get_config("bcc_self"), "1")
        self.assertEqual(second.get_config("bcc_self"), "1")

    def test_a_config_change_reaches_the_second_device(self):
        """A synced setting is the simplest device message there is.

        If this passes, device messages travel over the relay and the problem
        in `test_multidevice_sync_chat` is specific to the chat action; if it
        fails, no device message is going anywhere and the relay or the send
        is the place to look.
        """
        first = self.configured_account()
        second = first.clone()
        second.start_io()
        self.assertEqual(
            address_of(second),
            address_of(first),
            "the clone is not on the same mailbox as the device it came from",
        )

        # A device that is still starting up selects INBOX, is told about a
        # message between commands, and then idles without fetching it; a rename
        # in that window measures the race rather than the device message. Wait
        # until both devices are listening before renaming.
        for _ in range(60):
            if idling_at(address_of(first)) >= 2:
                break
            time.sleep(1)
        self.assertGreaterEqual(
            idling_at(address_of(first)),
            2,
            "the two devices never sat idle at the relay, so a device message "
            "could not be delivered to a listening device",
        )

        before = delivered_to(address_of(first))
        first.set_config("displayname", "renamed on the first device")
        deadline = time.time() + 120
        seen = None
        while time.time() < deadline:
            seen = second.get_config("displayname")
            if seen == "renamed on the first device":
                break
            time.sleep(2)
        after = delivered_to(address_of(first))
        self.assertGreater(
            after,
            before,
            "the first device sent no message to its own address, so no device "
            "message left it at all",
        )
        self.assertEqual(seen, "renamed on the first device")

    def test_the_two_devices_share_the_address(self):
        first = self.configured_account()
        second = first.clone()
        self.assertEqual(first.get_config("addr"), second.get_config("addr"))


if __name__ == "__main__":
    unittest.main()
