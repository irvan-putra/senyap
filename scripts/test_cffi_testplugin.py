"""Offline tests for the CFFI package's pytest plugin."""

import types
import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import testplugin  # noqa: E402


class FakeParserGroup:
    def __init__(self):
        self.options = []

    def addoption(self, *args, **kwargs):
        self.options.append((args, kwargs))


class FakeParser:
    def __init__(self):
        self.group = FakeParserGroup()

    def getgroup(self, name):
        self.group.name = name
        return self.group


class FakeConfig:
    def __init__(self, chatmail=None, ignored=False, extra_info=False):
        self.options = {"--chatmail": chatmail, "--ignored": ignored, "--extra-info": extra_info}
        self.option = types.SimpleNamespace()
        self.pluginmanager = mock.Mock()

    def getoption(self, name):
        return self.options.get(name)

    def getvalue(self, name):
        return self.options.get(name)


class OptionTests(unittest.TestCase):
    def test_addoption_registers_every_flag(self):
        parser = FakeParser()
        testplugin.pytest_addoption(parser)
        names = [args[0] for args, _ in parser.group.options]
        self.assertEqual(
            names,
            ["--chatmail", "--ignored", "--strict-tls", "--extra-info", "--debug-setup"],
        )

    def test_configure_takes_the_domain_from_the_environment(self):
        config = FakeConfig()
        with mock.patch.dict("os.environ", {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                mock.patch.object(testplugin.deltachat, "register_global_plugin"):
            testplugin.pytest_configure(config)
        self.assertEqual(config.option.chatmail, "relay.example")
        config.pluginmanager.register.assert_called_once()

    def test_configure_keeps_the_command_line_domain(self):
        config = FakeConfig(chatmail="from-flag")
        with mock.patch.dict("os.environ", {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                mock.patch.object(testplugin.deltachat, "register_global_plugin"):
            testplugin.pytest_configure(config)
        self.assertFalse(hasattr(config.option, "chatmail"))

    def test_report_header(self):
        info = {
            "deltachat_core_version": "2.70.0",
            "sqlite_version": "3.45",
            "journal_mode": "wal",
        }
        config = FakeConfig(chatmail="relay.example")
        with mock.patch.object(testplugin, "get_core_info", return_value=info):
            header = testplugin.pytest_report_header(config)
        self.assertIn("Deltachat core=2.70.0", header[0])
        self.assertIn("Chatmail account provider: relay.example", header[1])


class LoggingAspectTests(unittest.TestCase):
    def setUp(self):
        self.config = FakeConfig()
        with mock.patch.object(testplugin.deltachat, "register_global_plugin"):
            testplugin.pytest_configure(self.config)
        self.aspect = self.config.pluginmanager.register.call_args[0][0]

    def test_accounts_are_tracked(self):
        account = mock.Mock()
        self.aspect.dc_account_init(account)
        self.aspect.disable_logging(mock.Mock(funcargs={}))
        account.disable_logging.assert_called_once()
        self.aspect.enable_logging(mock.Mock(funcargs={}))
        account.enable_logging.assert_called_once()

    def test_factory_logging_default_is_set(self):
        factory = mock.Mock()
        item = mock.Mock(funcargs={"acfactory": factory})
        self.aspect.disable_logging(item)
        factory.set_logging_default.assert_called_with(False)
        self.aspect.enable_logging(item)
        factory.set_logging_default.assert_called_with(True)

    def test_ignored_marker_skips(self):
        item = mock.Mock()
        item.get_closest_marker.return_value = object()
        item.config = FakeConfig(ignored=False)
        generator = self.aspect.pytest_runtest_setup(item)
        with mock.patch.object(testplugin.pytest, "skip", side_effect=RuntimeError("skip")) as skip:
            with self.assertRaises(RuntimeError):
                next(generator)
        skip.assert_called_once()

    def test_setup_enables_then_disables(self):
        item = mock.Mock()
        item.get_closest_marker.return_value = None
        item.funcargs = {}
        generator = self.aspect.pytest_runtest_setup(item)
        next(generator)
        with self.assertRaises(StopIteration):
            generator.send(None)
        self.assertTrue(self.aspect._accounts is not None)

    def test_teardown_logging_follows_the_option(self):
        item = mock.Mock()
        item.funcargs = {}
        item.config = FakeConfig(extra_info=True)
        with mock.patch.object(self.aspect, "enable_logging") as enable, \
                mock.patch.object(self.aspect, "disable_logging") as disable:
            generator = self.aspect.pytest_runtest_teardown(item)
            next(generator)
            with self.assertRaises(StopIteration):
                generator.send(None)
        enable.assert_called_once()
        disable.assert_called_once()

    def test_pyfunc_call_toggles_logging(self):
        item = mock.Mock()
        item.funcargs = {}
        with mock.patch.object(self.aspect, "enable_logging") as enable, \
                mock.patch.object(self.aspect, "disable_logging") as disable:
            generator = self.aspect.pytest_pyfunc_call(item)
            next(generator)
            with self.assertRaises(StopIteration):
                generator.send(None)
        enable.assert_called_once()
        disable.assert_called_once()


class DataFixtureTests(unittest.TestCase):
    def test_paths_are_derived_from_the_test_file(self):
        request = mock.Mock()
        request.fspath.strpath = "/tmp/test_x.py"
        data = testplugin.data.__wrapped__(request)
        self.assertEqual(len(data.paths), 3)
        self.assertTrue(data.paths[0].endswith("data"))

    def test_missing_path_returns_none(self):
        request = mock.Mock()
        request.fspath.strpath = "/tmp/test_x.py"
        data = testplugin.data.__wrapped__(request)
        self.assertIsNone(data.get_path("nope/missing.txt"))
        self.assertIsNone(data.read_path("nope/missing.txt"))


class ACSetupTests(unittest.TestCase):
    def setUp(self):
        self.setup = testplugin.ACSetup(init_time=0)

    def fake_account(self):
        account = mock.Mock()
        account._logid = "logid"
        account._evtracker = mock.Mock()
        return account

    def test_start_configure_tracks_the_account(self):
        account = self.fake_account()
        self.setup.start_configure(account)
        self.assertEqual(self.setup._account2state[account], testplugin.ACSetup.CONFIGURING)
        account.configure.assert_called_once()
        tracker = account.add_account_plugin.call_args[0][0]
        tracker.ac_configure_completed(True, None)
        self.assertEqual(self.setup._configured_events.get_nowait(), (account, True, None))

    def test_wait_one_configured(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURING
        self.setup._configured_events.put((account, True, None))
        with mock.patch.object(self.setup, "init_imap") as imap, \
                mock.patch.object(self.setup, "init_logging") as logging_:
            self.setup.wait_one_configured(account)
        imap.assert_called_once_with(account)
        logging_.assert_called_once_with(account)
        self.assertEqual(self.setup._account2state[account], testplugin.ACSetup.CONFIGURED)

    def test_wait_one_configured_skips_a_configured_account(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURED
        with mock.patch.object(self.setup, "init_imap") as imap:
            self.setup.wait_one_configured(account)
        imap.assert_not_called()

    def test_bring_online_starts_configured_accounts(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURED
        with mock.patch.object(self.setup, "_onconfigure_start_io") as start:
            self.setup.bring_online()
        start.assert_called_once_with(account)
        self.assertEqual(self.setup._account2state[account], testplugin.ACSetup.IDLEREADY)

    def test_bring_online_waits_for_configuring_accounts(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURING
        self.setup._configured_events.put((account, True, None))
        with mock.patch.object(self.setup, "_onconfigure_start_io") as start:
            self.setup.bring_online()
        start.assert_called_once_with(account)

    def test_failed_configure_fails_the_test(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURING
        self.setup._configured_events.put((account, False, "boom"))
        with mock.patch.object(testplugin.pytest, "fail", side_effect=RuntimeError("fail")) as fail:
            with self.assertRaises(RuntimeError):
                self.setup._pop_config_success()
        fail.assert_called_once()

    def test_pop_applies_the_pending_config(self):
        account = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURING
        self.setup._account2config[account] = {"displayname": "Alice"}
        self.setup._configured_events.put((account, True, None))
        self.assertIs(self.setup._pop_config_success(), account)
        account.update_config.assert_called_once_with({"displayname": "Alice"})

    def test_onconfigure_start_io(self):
        account = self.fake_account()
        with mock.patch.object(self.setup, "init_imap"), mock.patch.object(
            self.setup, "init_logging"
        ):
            self.setup._onconfigure_start_io(account)
        account.start_io.assert_called_once()
        account._evtracker.wait_idle_inbox_ready.assert_called_once()

    def test_init_logging_registers_a_logger(self):
        account = self.fake_account()
        with mock.patch.object(testplugin, "FFIEventLogger") as logger:
            self.setup.init_logging(account)
        account.add_account_plugin.assert_called_once_with(
            logger.return_value, name="logger-logid"
        )

    def test_init_imap_is_idempotent(self):
        account = self.fake_account()
        account.is_configured.return_value = True
        del account.direct_imap
        import deltachat.direct_imap  # noqa: F401

        with mock.patch("deltachat.direct_imap.DirectImap") as imap:
            self.setup.init_imap(account)
            self.setup.init_imap(account)
        imap.assert_called_once_with(account)


if __name__ == "__main__":
    unittest.main()
