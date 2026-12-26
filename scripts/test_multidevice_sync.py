"""What a second device ends up with, measured against the relay.

`test_multidevice_sync_chat` hangs waiting for a chatlist event after a clone,
and the question it raises is whether device sync is enabled at all on the two
devices. `should_send_sync_msgs` (`src/config.rs:590`) needs `sync_msgs` and
`bcc_self` on the device that sends, so this asserts both on both devices
after a real clone.

It needs a chatmail relay, so it runs in the job step that starts the fake
relay rather than in the fork's own suite, which has no relay and skips here.
"""

import os
import tempfile
import unittest

from deltachat_rpc_client import DeltaChat, Rpc

DOMAIN = os.environ.get("CHATMAIL_DOMAIN")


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

    def test_the_two_devices_share_the_address(self):
        first = self.configured_account()
        second = first.clone()
        self.assertEqual(first.get_config("addr"), second.get_config("addr"))


if __name__ == "__main__":
    unittest.main()
