"""Tests for the package's own entry points.

`deltachat/__init__.py` registers the event plugin and carries the small
command-line runner upstream ships. Neither is reached by the client tests, so
they are driven here with the account they create stood in for.
"""

import importlib
import sys
import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

import deltachat  # noqa: E402
from deltachat import hookspec  # noqa: E402


class GlobalPluginTest(unittest.TestCase):
    def test_a_plugin_registers_and_unregisters(self):
        class Plugin:
            @hookspec.global_hookimpl
            def dc_account_init(self, account):
                pass

        plugin = Plugin()
        plugin.dc_account_init(None)
        deltachat.register_global_plugin(plugin)
        manager = hookspec.Global._get_plugin_manager()
        self.assertIn(plugin, manager.get_plugins())
        deltachat.unregister_global_plugin(plugin)
        self.assertNotIn(plugin, manager.get_plugins())

    def test_the_events_plugin_is_registered_on_import(self):
        manager = hookspec.Global._get_plugin_manager()
        self.assertIn(deltachat.events, manager.get_plugins())


class RunCmdlineTest(unittest.TestCase):
    def test_it_runs_an_account_until_shutdown(self):
        account = mock.Mock()
        account.get_setup_contact_qr.return_value = "dcaccount:relay.test"
        account.get_config.return_value = "user@relay.test"
        with mock.patch.object(deltachat, "Account", return_value=account) as account_class:
            with mock.patch("builtins.print") as printed:
                deltachat.run_cmdline(
                    ["deltachat", "account.db", "--email", "user@relay.test", "--password", "pw"],
                    account_plugins=["plugin"],
                )
        account_class.assert_called_once_with("account.db")
        account.run_account.assert_called_once_with(
            addr="user@relay.test", password="pw", account_plugins=["plugin"], show_ffi=False
        )
        account.wait_shutdown.assert_called_once_with()
        self.assertEqual(printed.call_args_list[0].args[0], "dcaccount:relay.test")

    def test_it_takes_the_arguments_from_the_process_when_given_none(self):
        account = mock.Mock()
        account.get_config.return_value = "user@relay.test"
        with mock.patch.object(deltachat, "Account", return_value=account):
            with mock.patch("builtins.print"):
                with mock.patch.object(sys, "argv", ["deltachat", "account.db", "--show-ffi"]):
                    deltachat.run_cmdline()
        account.run_account.assert_called_once_with(
            addr=None, password=None, account_plugins=None, show_ffi=True
        )


class VersionFallbackTest(unittest.TestCase):
    def test_a_package_without_metadata_reports_an_unknown_version(self):
        import importlib.metadata

        real_version = importlib.metadata.version

        def version(name):
            if name == "deltachat":
                raise importlib.metadata.PackageNotFoundError(name)
            return real_version(name)

        self.assertTrue(version("pytest"))

        # Reloading runs the module body again, which registers the events
        # plugin a second time unless it is taken out first.
        deltachat.unregister_global_plugin(deltachat.events)
        with mock.patch.object(importlib.metadata, "version", side_effect=version):
            module = importlib.reload(deltachat)
            self.assertEqual(module.__version__, "0.0.0.dev0-unknown")
        deltachat.unregister_global_plugin(deltachat.events)
        importlib.reload(deltachat)


if __name__ == "__main__":
    unittest.main()
