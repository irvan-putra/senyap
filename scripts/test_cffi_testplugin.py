"""Offline tests for the CFFI package's pytest plugin."""

import io
import pathlib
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
        # pytest stores a command-line option under its flag, and the plugin
        # asks for it by the bare name ("ignored"), so both spellings resolve.
        if name in self.options:
            return self.options[name]
        return self.options.get("--" + name)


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

    def test_report_header_without_a_chatmail_option(self):
        info = {
            "deltachat_core_version": "2.70.0",
            "sqlite_version": "3.45",
            "journal_mode": "wal",
        }
        with mock.patch.object(testplugin, "get_core_info", return_value=info):
            header = testplugin.pytest_report_header(FakeConfig(chatmail=None))
        self.assertEqual(len(header), 1)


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

    def test_an_ignored_marker_runs_when_ignored_is_on(self):
        item = mock.Mock()
        item.get_closest_marker.return_value = object()
        item.config = FakeConfig(ignored=True)
        item.funcargs = {}
        generator = self.aspect.pytest_runtest_setup(item)
        with mock.patch.object(testplugin.pytest, "skip") as skip:
            next(generator)
            with self.assertRaises(StopIteration):
                generator.send(None)
        skip.assert_not_called()

    def test_teardown_without_extra_info_leaves_logging_alone(self):
        item = mock.Mock()
        item.funcargs = {}
        item.config = FakeConfig(extra_info=False)
        with mock.patch.object(self.aspect, "enable_logging") as enable, \
                mock.patch.object(self.aspect, "disable_logging") as disable:
            generator = self.aspect.pytest_runtest_teardown(item)
            next(generator)
            with self.assertRaises(StopIteration):
                generator.send(None)
        enable.assert_not_called()
        disable.assert_not_called()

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

    def test_wait_one_configured_ignores_another_accounts_success(self):
        account = self.fake_account()
        other = self.fake_account()
        self.setup._account2state[account] = testplugin.ACSetup.CONFIGURING
        self.setup._configured_events.put((other, True, None))
        self.setup._configured_events.put((account, True, None))
        with mock.patch.object(self.setup, "init_imap") as imap, \
                mock.patch.object(self.setup, "init_logging"):
            self.setup.wait_one_configured(account)
        imap.assert_called_once_with(account)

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


class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.request = mock.Mock()
        self.tmpdir = mock.Mock()
        self.tmpdir.mkdir.return_value.join.return_value.strpath = "/tmp/dc.db"
        self.data = mock.Mock()
        self.pytestconfig = mock.Mock()
        self.pytestconfig.getoption.return_value = None
        self.request.config = self.pytestconfig
        with mock.patch.object(testplugin.time, "time", return_value=100.0):
            self.factory = testplugin.ACFactory(self.request, self.tmpdir, self.data)

    def test_initial_state(self):
        self.assertEqual(self.factory._accounts, [])
        self.assertFalse(self.factory._logging)
        self.request.addfinalizer.assert_called_once_with(self.factory.finalize)

    def test_logging_default(self):
        self.factory.set_logging_default(True)
        self.assertTrue(self.factory._logging)

    def test_remove_preconfigured_keys(self):
        self.factory.remove_preconfigured_keys()
        self.assertEqual(self.factory._preconfigured_keys, [])

    def test_liveconfig_needs_a_domain(self):
        with mock.patch.object(testplugin.pytest, "skip", side_effect=RuntimeError("skip")):
            with self.assertRaises(RuntimeError):
                self.factory.get_next_liveconfig()

    def test_liveconfig_generates_credentials(self):
        self.pytestconfig.getoption.side_effect = lambda name: (
            "relay.example" if name == "--chatmail" else False
        )
        with mock.patch.object(testplugin.random, "choices", return_value=list("abcdef")):
            config = self.factory.get_next_liveconfig()
        self.assertEqual(config["addr"], "ci-abcdef@relay.example")
        self.assertEqual(config["mail_pw"], "ci-abcdef$ci-abcdef")
        self.assertNotIn("imap_certificate_checks", config)

    def test_liveconfig_with_strict_tls(self):
        self.pytestconfig.getoption.side_effect = lambda name: (
            "relay.example" if name == "--chatmail" else name == "--strict-tls"
        )
        with mock.patch.object(testplugin.random, "choices", return_value=list("abcdef")):
            config = self.factory.get_next_liveconfig()
        self.assertEqual(
            config["imap_certificate_checks"], str(testplugin.const.DC_CERTCK_STRICT)
        )

    def test_unconfigured_account(self):
        with mock.patch.object(testplugin, "Account") as account:
            result = self.factory.get_unconfigured_account()
        self.assertEqual(result._logid, "ac1")
        self.assertEqual(self.factory._accounts, [result])
        account.assert_called_once_with("/tmp/dc.db", logging=False, closed=False)

    def test_unconfigured_account_with_debug_setup(self):
        self.pytestconfig.getoption.side_effect = lambda name: name == "--debug-setup"
        with mock.patch.object(testplugin, "Account"), mock.patch.object(
            self.factory._acsetup, "init_logging"
        ) as init:
            self.factory.get_unconfigured_account()
        init.assert_called_once()

    def test_preconfigure_key_uses_the_data_file(self):
        account = mock.Mock()
        self.data.read_path.return_value = "SECRET"
        self.assertTrue(self.factory._preconfigure_key(account))
        account._preconfigure_keypair.assert_called_once_with("SECRET")
        self.assertEqual(
            self.factory._preconfigured_keys, ["bob", "charlie", "dom", "elena", "fiona"]
        )

    def test_preconfigure_key_without_a_file(self):
        account = mock.Mock()
        self.data.read_path.return_value = None
        self.assertIsNone(self.factory._preconfigure_key(account))
        account._preconfigure_keypair.assert_not_called()

    def test_preconfigure_key_with_none_left(self):
        account = mock.Mock()
        self.factory.remove_preconfigured_keys()
        self.assertIsNone(self.factory._preconfigure_key(account))

    def test_prepare_account_from_liveconfig(self):
        self.pytestconfig.getoption.return_value = False
        account = mock.Mock()
        with mock.patch.object(self.factory, "get_unconfigured_account", return_value=account):
            result = self.factory.prepare_account_from_liveconfig(
                {"addr": "a@b", "mail_pw": "pw"}
            )
        self.assertIs(result, account)
        config = account.update_config.call_args[0][0]
        self.assertFalse(config["bcc_self"])
        self.assertFalse(config["sync_msgs"])

    def test_prepare_account_from_liveconfig_requires_credentials(self):
        with mock.patch.object(self.factory, "get_unconfigured_account"):
            with self.assertRaises(AssertionError):
                self.factory.prepare_account_from_liveconfig({"addr": "a@b"})

    def test_new_online_configuring_account_starts_configure(self):
        account = mock.Mock()
        with mock.patch.object(
            self.factory, "prepare_account_from_liveconfig", return_value=account
        ), mock.patch.object(
            self.factory,
            "get_next_liveconfig",
            return_value={"addr": "a@b", "mail_pw": "pw"},
        ), mock.patch.object(self.factory._acsetup, "start_configure") as start:
            self.assertIs(self.factory.new_online_configuring_account(), account)
        start.assert_called_once_with(account)

    def test_new_online_configuring_account_clones(self):
        source = mock.Mock()
        source.get_config.side_effect = lambda key: {
            "addr": "a@b",
            "mail_pw": "pw",
            "imap_certificate_checks": None,
        }[key]
        with mock.patch.object(
            self.factory, "prepare_account_from_liveconfig", return_value=mock.Mock()
        ) as prepare, mock.patch.object(self.factory._acsetup, "start_configure"):
            self.factory.new_online_configuring_account(cloned_from=source)
        self.assertEqual(
            prepare.call_args[0][0],
            {"addr": "a@b", "mail_pw": "pw", "imap_certificate_checks": None},
        )

    def test_wait_configured_and_bring_online(self):
        with mock.patch.object(self.factory._acsetup, "wait_one_configured") as wait:
            self.factory.wait_configured("account")
        wait.assert_called_once_with("account")
        with mock.patch.object(self.factory._acsetup, "bring_online") as bring:
            self.factory.bring_accounts_online()
        bring.assert_called_once()

    def test_get_online_accounts(self):
        with mock.patch.object(
            self.factory, "new_online_configuring_account", side_effect=["a", "b"]
        ), mock.patch.object(self.factory, "bring_accounts_online") as bring:
            self.assertEqual(self.factory.get_online_accounts(2), ["a", "b"])
        bring.assert_called_once()

    def test_finalize_shuts_everything_down(self):
        finalizer = mock.Mock()
        account = mock.Mock()
        imap = mock.Mock()
        account.direct_imap = imap
        self.factory._finalizers.append(finalizer)
        self.factory._accounts.append(account)
        self.factory.finalize()
        finalizer.assert_called_once()
        imap.shutdown.assert_called_once()
        account.shutdown.assert_called_once()
        account.disable_logging.assert_called_once()
        self.assertEqual(self.factory._accounts, [])


    def test_finalize_skips_a_forgotten_account_and_one_without_imap(self):
        # run_bot_process leaves None in the list in place of the bot account,
        # and an account that never got an imap connection has none to shut down.
        bare = mock.Mock(spec=["shutdown", "disable_logging"])
        self.factory._accounts.extend([None, bare])
        self.factory.finalize()
        bare.shutdown.assert_called_once()
        bare.disable_logging.assert_called_once()


class FactoryHelpersTests(unittest.TestCase):
    def setUp(self):
        self.factory = testplugin.ACFactory.__new__(testplugin.ACFactory)
        self.factory._finalizers = []
        self.factory._accounts = []
        self.factory.data = mock.Mock()
        self.factory.tmpdir = mock.Mock()
        self.factory._acsetup = mock.Mock()
        self.factory._acsetup._account2state = {}
        self.factory._acsetup.IDLEREADY = "IDLEREADY"

    def test_accepted_chat(self):
        ac1, ac2 = mock.Mock(), mock.Mock()
        self.factory.get_accepted_chat(ac1, ac2)
        ac2.create_chat.assert_called_once_with(ac1)
        ac1.create_chat.assert_called_once_with(ac2)

    def test_introduce_each_other(self):
        ac1, ac2 = mock.Mock(), mock.Mock()
        chat = mock.Mock()
        self.factory.get_accepted_chat = mock.Mock(return_value=chat)
        ac1.create_chat.return_value = chat
        self.factory.introduce_each_other([ac1, ac2])
        chat.send_text.assert_called()
        ac1._evtracker.wait_next_incoming_message.assert_called_once()
        ac2._evtracker.wait_next_incoming_message.assert_called_once()

    def test_introduce_each_other_without_sending(self):
        ac1, ac2 = mock.Mock(), mock.Mock()
        self.factory.get_accepted_chat = mock.Mock(return_value=mock.Mock())
        self.factory.introduce_each_other([ac1, ac2], sending=False)
        ac1._evtracker.wait_next_incoming_message.assert_not_called()

    def test_dump_imap_summary(self):
        account = mock.Mock()
        account.direct_imap = mock.Mock()
        self.factory._accounts = [account]
        logfile = mock.Mock()
        self.factory.dump_imap_summary(logfile)
        account.dump_account_info.assert_called_once_with(logfile=logfile)
        account.direct_imap.dump_imap_structures.assert_called_once()

    def test_dump_imap_summary_without_imap(self):
        account = mock.Mock(spec=["dump_account_info"])
        self.factory._accounts = [account]
        self.factory.dump_imap_summary(mock.Mock())
        account.dump_account_info.assert_called_once()

    def test_run_bot_process(self):
        module = mock.Mock()
        module.__file__ = "/tmp/bot.py"
        account = mock.Mock()
        account.db_path = "/tmp/dc.db"
        account._logid = "ac1"
        self.factory.get_next_liveconfig = mock.Mock(
            return_value={"addr": "a@b", "mail_pw": "pw"}
        )
        self.factory.prepare_account_from_liveconfig = mock.Mock(return_value=account)
        self.factory.wait_configured = mock.Mock()
        self.factory._accounts = [account]
        with mock.patch.object(testplugin.subprocess, "Popen") as popen, \
                mock.patch.object(testplugin, "BotProcess") as bot_class:
            bot = self.factory.run_bot_process(module, ffi=False)
        args = popen.call_args[1]["args"]
        self.assertNotIn("--show-ffi", args)
        self.assertIn("/tmp/bot.py", args)
        self.assertIs(bot, bot_class.return_value)
        self.assertEqual(self.factory._accounts, [None])
        self.assertEqual(self.factory._finalizers, [bot.kill])


    def test_run_bot_process_with_ffi_asks_the_bot_to_show_it(self):
        module = mock.Mock()
        module.__file__ = "/tmp/bot.py"
        account = mock.Mock()
        account.db_path = "/tmp/dc.db"
        account._logid = "ac1"
        self.factory.get_next_liveconfig = mock.Mock(
            return_value={"addr": "a@b", "mail_pw": "pw"}
        )
        self.factory.prepare_account_from_liveconfig = mock.Mock(return_value=account)
        self.factory.wait_configured = mock.Mock()
        self.factory._accounts = [account]
        with mock.patch.object(testplugin.subprocess, "Popen") as popen, \
                mock.patch.object(testplugin, "BotProcess"):
            self.factory.run_bot_process(module)
        self.assertIn("--show-ffi", popen.call_args[1]["args"])


class BotProcessTests(unittest.TestCase):
    def make(self, lines):
        popen = mock.Mock()
        popen.stdout.readline.side_effect = list(lines) + [""]
        bot = testplugin.BotProcess(popen, addr="a@b")
        bot.stdout_thread.join(timeout=5)
        return bot, popen

    def test_reads_stdout_into_the_queue(self):
        bot, popen = self.make(["one\n", "two\n"])
        self.assertEqual(bot.qr, "one\n")
        self.assertEqual(bot.stdout_queue.get(timeout=1), "two")
        self.assertIsNone(bot.stdout_queue.get(timeout=1))

    def test_kill_and_wait(self):
        bot, popen = self.make([])
        bot.kill()
        popen.kill.assert_called_once()
        bot.wait(timeout=1)
        popen.wait.assert_called_once_with(timeout=1)

    def test_fnmatch_lines_matches(self):
        # The first line is taken as the invite link, so the pattern is matched
        # against what comes after it.
        bot, _ = self.make(["qr\n", "hello world\n"])
        bot.fnmatch_lines("hello*")

    def test_fnmatch_lines_reports_the_lines_it_ignored_before_a_match(self):
        bot, _ = self.make(["qr\n", "noise\n", "hello world\n"])
        with mock.patch("builtins.print") as printed:
            bot.fnmatch_lines("hello*")
        printed_lines = [call.args for call in printed.call_args_list if call.args]
        self.assertTrue(any("noise" in str(args) for args in printed_lines))

    def test_fnmatch_lines_says_what_it_ignored_when_the_stream_ends(self):
        bot, _ = self.make(["qr\n", "noise\n"])
        with mock.patch("builtins.print") as printed:
            with self.assertRaises(IOError):
                bot.fnmatch_lines("nothing*")
        printed_lines = [str(call.args) for call in printed.call_args_list if call.args]
        self.assertTrue(any("terminated after these lines" in line for line in printed_lines))
        self.assertTrue(any("noise" in line for line in printed_lines))

    def test_fnmatch_lines_raises_when_the_stream_ends(self):
        bot, _ = self.make([])
        with self.assertRaises(IOError):
            bot.fnmatch_lines("nothing*")


class AccountFactoryFixtureTests(unittest.TestCase):
    def run_fixture(self, failed, extra_info):
        request = mock.Mock()
        request.node.rep_call.failed = failed
        request.config.getoption.return_value = extra_info
        tmpdir = mock.Mock()
        data = mock.Mock()
        with mock.patch.object(testplugin, "ACFactory") as factory_class, \
                mock.patch.object(testplugin.io, "StringIO", return_value=io.StringIO()), \
                mock.patch("builtins.print"):
            generator = testplugin.acfactory.__wrapped__(request, tmpdir, data)
            factory = next(generator)
            with self.assertRaises(StopIteration):
                next(generator)
        factory_class.assert_called_once_with(request=request, tmpdir=tmpdir, data=data)
        return factory

    def test_a_failed_test_dumps_the_imap_summary(self):
        factory = self.run_fixture(failed=True, extra_info=True)
        factory.dump_imap_summary.assert_called_once()

    def test_a_passing_test_dumps_nothing(self):
        factory = self.run_fixture(failed=False, extra_info=True)
        factory.dump_imap_summary.assert_not_called()

    def test_a_failed_test_without_extra_info_dumps_nothing(self):
        factory = self.run_fixture(failed=True, extra_info=False)
        factory.dump_imap_summary.assert_not_called()


class SmallFixtureTests(unittest.TestCase):
    def test_tmp_db_path(self):
        tmpdir = mock.Mock()
        tmpdir.join.return_value.strpath = "/tmp/test.db"
        self.assertEqual(testplugin.tmp_db_path.__wrapped__(tmpdir), "/tmp/test.db")

    def test_lp_printer(self):
        printer = testplugin.lp.__wrapped__()
        with mock.patch("builtins.print") as printed:
            printer.sec("title")
            printer.step("one")
            printer.indent("text")
        self.assertEqual(printed.call_count, 4)

    def test_makereport_sets_the_phase_attribute(self):
        item = mock.Mock(spec=["rep_setup"])
        report = mock.Mock(when="setup")
        outcome = mock.Mock()
        outcome.get_result.return_value = report
        generator = testplugin.pytest_runtest_makereport(item, None)
        next(generator)
        with self.assertRaises(StopIteration):
            generator.send(outcome)
        self.assertIs(item.rep_setup, report)


class CffiDataFixtureTests(unittest.TestCase):
    def test_missing_path_is_reported(self):
        request = mock.Mock()
        request.fspath.strpath = "/tmp/test_x.py"
        data = testplugin.data.__wrapped__(request)
        with mock.patch("builtins.print") as printed:
            self.assertIsNone(data.get_path("nope/missing.txt"))
        self.assertIn("WARNING", printed.call_args[0][0])

    def test_read_path_reads_an_existing_file(self):
        import tempfile

        request = mock.Mock()
        request.fspath.strpath = "/tmp/test_x.py"
        data = testplugin.data.__wrapped__(request)
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "file.txt").write_text("content")
            data.paths = [tmp]
            self.assertEqual(data.read_path("file.txt"), "content")
            self.assertIsNone(data.read_path("missing.txt"))


class PseudoConfiguredAccountTests(FactoryTests):
    def test_pseudo_configured_account(self):
        account = mock.Mock()
        account._logid = "ac1"
        account.is_configured.return_value = True
        with mock.patch.object(
            self.factory, "get_unconfigured_account", return_value=account
        ), mock.patch.object(testplugin.lib, "dc_add_pseudo_transport") as add, \
                mock.patch.object(self.factory, "_preconfigure_key") as key, \
                mock.patch.object(self.factory._acsetup, "init_logging") as init:
            result = self.factory.get_pseudo_configured_account()
        self.assertIs(result, account)
        add.assert_called_once()
        key.assert_called_once_with(account)
        init.assert_called_once_with(account)
        account.set_config.assert_called_once_with("displayname", "ac1")

    def test_pseudo_configured_account_with_a_passphrase(self):
        account = mock.Mock()
        account._logid = "ac1"
        account.is_configured.return_value = True
        with mock.patch.object(
            self.factory, "get_unconfigured_account", return_value=account
        ) as get, mock.patch.object(testplugin.lib, "dc_add_pseudo_transport"), \
                mock.patch.object(self.factory, "_preconfigure_key"), \
                mock.patch.object(self.factory._acsetup, "init_logging"):
            self.factory.get_pseudo_configured_account("secret")
        get.assert_called_once_with(closed=True)
        account.open.assert_called_once_with("secret")


if __name__ == "__main__":
    unittest.main()
