"""Offline tests for the command line runner in _utils."""

import sys
import time
import unittest

from deltachat_rpc_client import _utils, rpc as rpc_module
from deltachat_rpc_client._utils import _forever, run_bot_cli, run_client_cli


class _FutureCall:
    """Mimic the futuremethod call shape used by Account.add_or_update_transport."""

    def __init__(self, fn):
        self.fn = fn

    def __call__(self, *args):
        return self.fn(*args)

    def future(self, *args):
        return lambda: self.fn(*args)


class FakeRpc:
    """Stand-in for Rpc used by _run_cli, patched in place of the real class."""

    instances = []
    default_configured = True

    def __init__(self, accounts_dir=None, **kwargs):
        self.accounts_dir = accounts_dir
        self.kwargs = kwargs
        self.calls = []
        self.configured = FakeRpc.default_configured
        self.events = [{"kind": "Info"}]
        self.add_or_update_transport = _FutureCall(self._add_or_update_transport)
        FakeRpc.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_system_info(self):
        self.calls.append(("get_system_info",))
        return {"deltachat_core_version": "2.69.0"}

    def get_all_account_ids(self):
        self.calls.append(("get_all_account_ids",))
        return []

    def add_account(self):
        self.calls.append(("add_account",))
        return 1

    def is_configured(self, account_id):
        self.calls.append(("is_configured", account_id))
        return self.configured

    def start_io(self, account_id):
        self.calls.append(("start_io", account_id))

    def wait_for_event(self, account_id):
        self.calls.append(("wait_for_event", account_id))
        # Give the daemon configure thread started by _run_cli a moment to run.
        time.sleep(0.05)
        return self.events.pop(0)

    def _add_or_update_transport(self, account_id, params):
        self.calls.append(("add_or_update_transport", account_id, params))


class CliRunnerTests(unittest.TestCase):
    def setUp(self):
        FakeRpc.instances = []
        self.original = rpc_module.Rpc
        rpc_module.Rpc = FakeRpc

    def tearDown(self):
        rpc_module.Rpc = self.original

    def test_run_cli_configured_account(self):
        run_client_cli(argv=["prog", "/tmp/accounts"], until=lambda event: True)
        rpc = FakeRpc.instances[0]
        self.assertEqual(rpc.accounts_dir, "/tmp/accounts")
        self.assertIn(("add_account",), rpc.calls)
        self.assertIn(("start_io", 1), rpc.calls)
        self.assertIn(("wait_for_event", 1), rpc.calls)

    def test_run_bot_cli_uses_bot(self):
        seen = []
        from deltachat_rpc_client.events import RawEvent

        run_bot_cli(hooks=[(seen.append, RawEvent)], argv=["prog"], until=lambda event: True)
        self.assertEqual(len(seen), 1)

    def test_run_bot_cli_reads_the_process_command_line_when_no_argv_is_given(self):
        previous = sys.argv
        sys.argv = ["prog"]
        try:
            run_bot_cli(hooks=[], until=lambda event: True)
        finally:
            sys.argv = previous
        self.assertIsNone(FakeRpc.instances[0].accounts_dir)

    def test_unconfigured_account_requires_credentials(self):
        FakeRpc.default_configured = False
        try:
            with self.assertRaises(AssertionError):
                run_client_cli(argv=["prog"], until=lambda event: True)
        finally:
            FakeRpc.default_configured = True

    def test_unconfigured_account_configures_with_credentials(self):
        FakeRpc.default_configured = False
        try:
            run_client_cli(
                argv=["prog", "--email", "a@example.org", "--password", "pw"],
                until=lambda event: True,
            )
        finally:
            FakeRpc.default_configured = True
        rpc = FakeRpc.instances[0]
        for _ in range(20):
            calls = [c[0] for c in rpc.calls]
            if "add_or_update_transport" in calls:
                break
            time.sleep(0.05)
        self.assertIn("add_or_update_transport", calls)
        self.assertIn(("add_or_update_transport", 1, {"addr": "a@example.org", "password": "pw"}), rpc.calls)

    def test_forever_never_stops(self):
        self.assertFalse(_forever(None))

    def test_a_future_call_runs_when_it_is_called(self):
        calls = []
        call = _FutureCall(lambda value: calls.append(value) or value)
        self.assertEqual(call(1), 1)
        self.assertEqual(call.future(2)(), 2)
        self.assertEqual(calls, [1, 2])


if __name__ == "__main__":
    unittest.main()
