"""Offline tests for the client's pytest plugin, without a relay."""

import os
import pathlib
import stat
import sys
import types
import unittest
from unittest import mock

from deltachat_rpc_client import pytestplugin
from deltachat_rpc_client._utils import AttrDict


class FakeConfig:
    def __init__(self, worker=False):
        if worker:
            self.workerinput = {}


class AccountFactoryTests(unittest.TestCase):
    def setUp(self):
        self.deltachat = mock.Mock()
        self.factory = pytestplugin.RPCAccountFactory(self.deltachat)

    def test_unconfigured_account(self):
        self.deltachat.add_account.return_value = "account"
        self.assertEqual(self.factory.get_unconfigured_account(), "account")

    def test_unconfigured_bot_wraps_account(self):
        self.deltachat.add_account.return_value = mock.Mock()
        bot = self.factory.get_unconfigured_bot()
        self.assertEqual(bot.account, self.deltachat.add_account.return_value)

    def test_credentials_and_qr_use_the_domain(self):
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            addr, password = self.factory.get_credentials()
            self.assertTrue(addr.startswith("ci-"))
            self.assertTrue(addr.endswith("@relay.example"))
            self.assertEqual(password, f"{addr.split('@')[0]}${addr.split('@')[0]}")
            self.assertEqual(self.factory.get_account_qr(), "dcaccount:relay.example")

    def test_new_configured_bot_configures(self):
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            bot = self.factory.new_configured_bot()
        bot.account.add_or_update_transport.assert_called_once()
        params = bot.account.add_or_update_transport.call_args[0][0]
        self.assertTrue(params["addr"].endswith("@relay.example"))

    def test_send_message_to_a_contact(self):
        from_account = mock.Mock()
        to_account = mock.Mock()
        message = self.factory.send_message(
            to_account, from_account=from_account, text="hi"
        )
        from_account.create_contact.assert_called_once_with(to_account)
        from_account.create_contact.return_value.create_chat.return_value.send_message.assert_called_once_with(
            text="hi", file=None
        )
        self.assertEqual(message, from_account.create_contact.return_value.create_chat.return_value.send_message.return_value)

    def test_send_message_to_a_group(self):
        from_account = mock.Mock()
        to_account = mock.Mock()
        self.factory.send_message(
            to_account, from_account=from_account, text="hi", group="g"
        )
        from_account.create_group.assert_called_once_with("g")
        group = from_account.create_group.return_value
        group.add_contact.assert_called_once_with(from_account.create_contact.return_value)
        group.send_message.assert_called_once_with(text="hi", file=None)

    def test_send_message_creates_a_sender_when_none_given(self):
        sender = mock.Mock()
        self.factory.get_online_accounts = mock.Mock(return_value=[sender])
        self.factory.send_message(mock.Mock(), text="hi")
        self.factory.get_online_accounts.assert_called_once_with(1)
        sender.create_contact.assert_called_once()

    def test_process_message_waits_for_the_incoming_event(self):
        client = mock.Mock()
        client.run_until.return_value = AttrDict(kind="IncomingMsg")
        self.factory.send_message = mock.Mock()
        event = self.factory.process_message(client, text="hi")
        self.factory.send_message.assert_called_once()
        self.assertEqual(event.kind, "IncomingMsg")

    def test_accepted_chat_creates_it_from_both_sides(self):
        ac1, ac2 = mock.Mock(), mock.Mock()
        chat = self.factory.get_accepted_chat(ac1, ac2)
        ac2.create_chat.assert_called_once_with(ac1)
        ac1.create_chat.assert_called_once_with(ac2)
        self.assertEqual(chat, ac1.create_chat.return_value)

    def test_resetup_account_keeps_transports(self):
        old = mock.Mock()
        old.list_transports.return_value = [{"addr": "a@b"}]
        clone = mock.Mock()
        self.deltachat.add_account.return_value = clone
        result = self.factory.resetup_account(old)
        old.stop_io.assert_called_once()
        old.remove.assert_called_once()
        clone.add_or_update_transport.assert_called_once_with({"addr": "a@b"})
        clone.bring_online.assert_called_once()
        self.assertEqual(result, clone)

    def test_online_accounts_returns_one_per_request(self):
        first, second = mock.Mock(), mock.Mock()
        pending = [first, second]

        class Future:
            def future(self):
                return lambda: pending.pop(0)

        self.factory.get_online_account = Future()
        self.assertEqual(self.factory.get_online_accounts(2), [first, second])


class HeaderTests(unittest.TestCase):
    def test_report_header_without_a_server_binary(self):
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                mock.patch.object(pytestplugin.os, "get_exec_path", return_value=["/nonexistent"]):
            header = pytestplugin.pytest_report_header()
        self.assertEqual(header, ["CHATMAIL_DOMAIN: relay.example"])

    def test_report_header_reads_the_server_version(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            script = pathlib.Path(tmp) / "deltachat-rpc-server"
            script.write_text("#!/bin/sh\necho 'deltachat-rpc-server 2.69.0' >&2\n")
            script.chmod(script.stat().st_mode | stat.S_IEXEC)
            with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                    mock.patch.object(pytestplugin.os, "get_exec_path", return_value=[tmp]):
                header = pytestplugin.pytest_report_header()
        self.assertIn("deltachat-rpc-server 2.69.0", header[-1])


class ConfigureHookTests(unittest.TestCase):
    def test_configure_checks_the_domain(self):
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                mock.patch.object(pytestplugin, "check_chatmail_domain_and_warmup_dns_cache") as check:
            pytestplugin.pytest_configure(FakeConfig())
        check.assert_called_once_with("relay.example")

    def test_configure_without_a_domain_does_nothing(self):
        env = {k: v for k, v in os.environ.items() if k != "CHATMAIL_DOMAIN"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(pytestplugin, "check_chatmail_domain_and_warmup_dns_cache") as check:
            pytestplugin.pytest_configure(FakeConfig())
        check.assert_not_called()

    def test_configure_skips_workers(self):
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False), \
                mock.patch.object(pytestplugin, "check_chatmail_domain_and_warmup_dns_cache") as check:
            pytestplugin.pytest_configure(FakeConfig(worker=True))
        check.assert_not_called()

    def test_resolution_succeeds_after_one_failure(self):
        calls = []

        def resolve(domain, port):
            calls.append(domain)
            if len(calls) == 1:
                raise pytestplugin.socket.gaierror("not yet")
            return []

        with mock.patch.object(pytestplugin.socket, "getaddrinfo", side_effect=resolve), \
                mock.patch.object(pytestplugin.time, "sleep"):
            pytestplugin.check_chatmail_domain_and_warmup_dns_cache("relay.example")
        self.assertEqual(len(calls), 2)

    def test_resolution_gives_up(self):
        with mock.patch.object(
            pytestplugin.socket, "getaddrinfo", side_effect=pytestplugin.socket.gaierror("no")
        ), mock.patch.object(pytestplugin.time, "sleep"), mock.patch.object(
            pytestplugin.pytest, "exit", side_effect=SystemExit("exit")
        ) as exit_hook:
            with self.assertRaises(SystemExit):
                pytestplugin.check_chatmail_domain_and_warmup_dns_cache("relay.example")
        exit_hook.assert_called_once()


class FindPathTests(unittest.TestCase):
    def test_finds_a_binary(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            venv = pathlib.Path(tmp)
            bin_dir = venv / ("Scripts" if pytestplugin.platform.system() == "Windows" else "bin")
            bin_dir.mkdir()
            target = bin_dir / "python"
            target.write_text("")
            self.assertEqual(pytestplugin.find_path(venv, "python"), str(target))
            self.assertIsNone(pytestplugin.find_path(venv, "missing"))


class FixtureTests(unittest.TestCase):
    def test_rpcdata_finds_the_test_data(self):
        data = pytestplugin.rpcdata.__wrapped__()
        self.assertTrue(pathlib.Path(data.path).is_dir())
        self.assertTrue(os.path.isdir(data.path))

    def test_log_printer(self):
        printer = pytestplugin.log.__wrapped__()
        with self.assertLogs(level="INFO") as logs:
            printer.section("title")
            printer.step("step")
            printer.indent("text")
        joined = "\n".join(logs.output)
        self.assertIn("title", joined)
        self.assertIn("step", joined)
        self.assertIn("text", joined)


class CoreEnvTests(unittest.TestCase):
    def test_creates_the_venv_once_and_reuses_it(self):
        created = []
        factory_calls = []

        class Factory:
            def mktemp(self, name):
                created.append(name)
                return pathlib.Path("/tmp") / name

        with mock.patch.object(
            pytestplugin.subprocess, "check_call", side_effect=factory_calls.append
        ), mock.patch.object(
            pytestplugin,
            "find_path",
            side_effect=lambda venv, name: f"{venv}/{name}",
        ):
            factory = pytestplugin.get_core_python_env.__wrapped__(Factory())
            first = factory("2.69.0")
            second = factory("2.69.0")

        self.assertEqual(first, second)
        self.assertEqual(created, ["temp-2.69.0"])
        self.assertEqual(len(factory_calls), 2)
        self.assertIn("deltachat-rpc-server==2.69.0", factory_calls[1])

    def test_a_second_version_gets_its_own_venv(self):
        created = []

        class Factory:
            def mktemp(self, name):
                created.append(name)
                return pathlib.Path("/tmp") / name

        with mock.patch.object(pytestplugin.subprocess, "check_call"), mock.patch.object(
            pytestplugin, "find_path", side_effect=lambda venv, name: f"{venv}/{name}"
        ):
            factory = pytestplugin.get_core_python_env.__wrapped__(Factory())
            factory("2.69.0")
            factory("2.70.0")
        self.assertEqual(created, ["temp-2.69.0", "temp-2.70.0"])


class RemoteBobTests(unittest.TestCase):
    class Channel:
        def __init__(self, replies):
            self.replies = list(replies)
            self.sent = []

        def send(self, value):
            self.sent.append(value)

        def receive(self):
            return self.replies.pop(0)

    def test_remote_loop_configures_bob_and_answers_eval(self):
        channel = self.Channel(["2.69.0", ["bob-vcard"]])
        rpc = mock.MagicMock()
        bob = mock.Mock()
        bob.import_vcard.return_value = ["alice-contact"]
        bob.self_contact.make_vcard.return_value = "bob-vcard"
        dc = mock.Mock()
        dc.add_account.return_value = bob
        dc.rpc.get_system_info.return_value = {"deltachat_core_version": "2.69.0"}

        module = mock.Mock()
        module.Rpc = mock.Mock(return_value=rpc)
        module.DeltaChat = mock.Mock(return_value=dc)

        channel.replies = [
            ("/tmp/accounts", "/tmp/venv/bin/deltachat-rpc-server", "dclogin://x"),
            "alice-vcard",
            "1 + 1",
            "unserializable",
            None,
        ]
        with mock.patch.dict(sys.modules, {"deltachat_rpc_client": module}):
            with self.assertRaises(NameError):
                pytestplugin.remote_bob_loop(channel)
        bob.add_transport_from_qr.assert_called_once()
        bob.bring_online.assert_called_once()


class RemoteBobLoopEnd(unittest.TestCase):
    def test_the_remote_loop_ends_when_the_channel_closes(self):
        # A closed channel is the end of the session, not something to wait on.
        # Before this the loop sat on a channel whose far end was gone until
        # pytest-timeout killed the test.
        class ClosingChannel(RemoteBobTests.Channel):
            def receive(self):
                if not self.replies:
                    raise EOFError
                return super().receive()

        channel = ClosingChannel([])
        rpc = mock.MagicMock()
        bob = mock.Mock()
        bob.import_vcard.return_value = ["alice-contact"]
        bob.self_contact.make_vcard.return_value = "bob-vcard"
        dc = mock.Mock()
        dc.add_account.return_value = bob
        dc.rpc.get_system_info.return_value = {"deltachat_core_version": "2.69.0"}
        module = mock.Mock()
        module.Rpc = mock.Mock(return_value=rpc)
        module.DeltaChat = mock.Mock(return_value=dc)
        channel.replies = [
            ("/tmp/accounts", "/tmp/venv/bin/deltachat-rpc-server", "dclogin://x"),
            "alice-vcard",
        ]
        with mock.patch.dict(sys.modules, {"deltachat_rpc_client": module}):
            pytestplugin.remote_bob_loop(channel)
        bob.bring_online.assert_called_once()


class FactoryFixtures(unittest.TestCase):
    def test_new_configured_account(self):
        factory = pytestplugin.RPCAccountFactory(mock.Mock())
        account = mock.Mock()
        account.add_transport_from_qr.future.return_value = lambda: None
        account.is_configured.return_value = True
        factory.get_unconfigured_account = mock.Mock(return_value=account)
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            self.assertIs(factory.new_configured_account(), account)
        account.add_transport_from_qr.future.assert_called_once_with("dcaccount:relay.example")

    def test_rpc_fixture(self):
        tmp_path = pathlib.Path("/tmp/acfactory-test")
        with mock.patch.object(pytestplugin, "Rpc") as rpc_class:
            generator = pytestplugin.rpc.__wrapped__(tmp_path)
            server = next(generator)
            with self.assertRaises(StopIteration):
                next(generator)
        rpc_class.assert_called_once_with(accounts_dir=str(tmp_path / "accounts"))
        self.assertIs(server, rpc_class.return_value)

    def test_dc_and_acf_fixtures(self):
        rpc = mock.Mock()
        with mock.patch.object(pytestplugin, "DeltaChat") as manager:
            self.assertIs(pytestplugin.dc.__wrapped__(rpc), manager.return_value)
        manager.assert_called_once_with(rpc)
        factory = pytestplugin.acf.__wrapped__(rpc)
        self.assertIsInstance(factory, pytestplugin.RPCAccountFactory)
        self.assertIs(factory.deltachat, rpc)


class DataFixturePaths(unittest.TestCase):
    def test_get_path_and_read_path(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "file.txt").write_text("content")
            data = pytestplugin.rpcdata.__wrapped__()
            data.path = tmp
            self.assertTrue(data.get_path("file.txt").endswith("file.txt"))
            self.assertEqual(data.read_path("file.txt"), "content")
            with self.assertRaises(AssertionError):
                data.get_path("missing.txt")

    def test_read_path_returns_none_when_get_path_finds_nothing(self):
        data = pytestplugin.rpcdata.__wrapped__()
        data.get_path = lambda bn: None
        self.assertIsNone(data.read_path("missing.txt"))


class RemoteBobFactory(unittest.TestCase):
    def test_factory_builds_alice_and_eval(self):
        channel = mock.Mock()
        channel.receive.side_effect = ["v2.69.0", "bob-vcard"]
        gateway = mock.Mock()
        gateway.remote_exec.return_value = channel
        execnet = types.ModuleType("execnet")
        execnet.makegateway = mock.Mock(return_value=gateway)
        acf = mock.Mock()
        acf.get_credentials.return_value = ("alice@relay.example", "pw")
        alice = mock.Mock()
        alice.self_contact.make_vcard.return_value = "alice-vcard"
        acf.get_online_account.return_value = alice
        contact = mock.Mock()
        alice.import_vcard.return_value = [contact]
        tmp_path = pathlib.Path("/tmp/remote-bob")
        get_env = mock.Mock(return_value=("/usr/bin/python", "/usr/bin/deltachat-rpc-server"))
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            factory = pytestplugin._remote_bob_factory(
                tmp_path, acf, get_env, []
            )
            result = factory("2.69.0")
        self.assertEqual(result[0], alice)
        self.assertEqual(result[1], contact)
        self.assertTrue(callable(result[2]))
        sent = channel.send.call_args_list[0][0][0]
        self.assertIn("dclogin://", sent[2])

    def test_the_factory_keeps_pythonpath_out_of_the_worker(self):
        # The worker must run the versioned client from its own venv, and the
        # suite step exports PYTHONPATH for the coverage gate. A popen gateway
        # inherits it, so it is popped for the spawn and put back afterwards.
        seen = []
        gateway = mock.Mock()
        gateway.remote_exec.return_value = mock.Mock(
            receive=mock.Mock(side_effect=["v2.69.0", "bob-vcard"] * 2),
        )
        execnet = types.ModuleType("execnet")

        def makegateway(spec):
            seen.append(os.environ.get("PYTHONPATH"))
            return gateway

        execnet.makegateway = makegateway
        acf = mock.Mock()
        acf.get_credentials.return_value = ("alice@relay.example", "pw")
        alice = mock.Mock()
        alice.import_vcard.return_value = [mock.Mock()]
        acf.get_online_account.return_value = alice
        get_env = mock.Mock(return_value=("/usr/bin/python", "/usr/bin/server"))
        environment = {
            key: value for key, value in os.environ.items() if key != "PYTHONPATH"
        }
        environment["PYTHONPATH"] = "/tree/src"
        environment["CHATMAIL_DOMAIN"] = "relay.example"
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, environment, clear=True):
            factory = pytestplugin._remote_bob_factory(
                pathlib.Path("/tmp/remote-bob"), acf, get_env, []
            )
            factory("2.69.0")
            # Put back: the gate still measures the tree everywhere else.
            self.assertEqual(os.environ["PYTHONPATH"], "/tree/src")
        self.assertEqual(seen, [None])

        # And nothing is invented when the job did not set it at all.
        seen.clear()
        environment.pop("PYTHONPATH")
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, environment, clear=True):
            factory = pytestplugin._remote_bob_factory(
                pathlib.Path("/tmp/remote-bob"), acf, get_env, []
            )
            factory("2.69.0")
            self.assertNotIn("PYTHONPATH", os.environ)

    def test_the_fixture_closes_every_gateway_it_opened(self):
        # The fixture opens one gateway per call and hands back only the eval
        # closure, so nothing in the test holds the gateway. Without this
        # finalizer execnet closed the channel when the gateway was collected,
        # the next send raised "cannot send to <Channel id=N closed>", and the
        # remote process was left behind.
        gateways = []
        for _ in range(2):
            gateway = mock.Mock()
            gateway.remote_exec.return_value = mock.Mock(
                receive=mock.Mock(side_effect=["v2.69.0", "bob-vcard"]),
            )
            gateways.append(gateway)
        execnet = types.ModuleType("execnet")
        execnet.makegateway = mock.Mock(side_effect=gateways)
        acf = mock.Mock()
        acf.get_credentials.return_value = ("alice@relay.example", "pw")
        alice = mock.Mock()
        alice.import_vcard.return_value = [mock.Mock()]
        acf.get_online_account.return_value = alice
        opened = []
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            # The fixture yields the factory and closes every gateway it opened when
            # the test ends; driving the generator is what a fixture does for pytest.
            fixture = pytestplugin.alice_and_remote_bob.__wrapped__(
                pathlib.Path("/tmp/remote-bob"),
                acf,
                mock.Mock(return_value=("/usr/bin/python", "/usr/bin/server")),
            )
            factory = next(fixture)
            factory("2.69.0")
            factory("2.69.0")
            for gateway in gateways:
                gateway.exit.assert_not_called()
            with self.assertRaises(StopIteration):
                next(fixture)
        for gateway in gateways:
            gateway.exit.assert_called_once()

    def test_factory_adds_the_certificate_override_for_underscore_domains(self):
        channel = mock.Mock()
        channel.receive.side_effect = ["v2.69.0", "bob-vcard"]
        gateway = mock.Mock()
        gateway.remote_exec.return_value = channel
        execnet = types.ModuleType("execnet")
        execnet.makegateway = mock.Mock(return_value=gateway)
        acf = mock.Mock()
        acf.get_credentials.return_value = ("alice@_test.example", "pw")
        alice = mock.Mock()
        alice.import_vcard.return_value = [mock.Mock()]
        acf.get_online_account.return_value = alice
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "_test.example"}, clear=False):
            factory = pytestplugin._remote_bob_factory(
                pathlib.Path("/tmp/remote-bob"),
                acf,
                mock.Mock(return_value=("/usr/bin/python", "/usr/bin/server")),
            )
            factory("2.69.0")
        self.assertIn("ic=3", channel.send.call_args_list[0][0][0][2])


class RemainingPluginPaths(unittest.TestCase):
    def test_get_online_account_brings_it_online(self):
        factory = pytestplugin.RPCAccountFactory(mock.Mock())
        account = mock.Mock()
        factory.new_configured_account = mock.Mock()
        factory.new_configured_account.future = mock.Mock(
            return_value=lambda: account
        )
        self.assertIs(factory.get_online_account(), account)
        account.bring_online.assert_called_once()

    def test_data_fixture_raises_when_no_directory_exists(self):
        with mock.patch.object(pytestplugin.pathlib.Path, "parents", new=[]):
            with self.assertRaisesRegex(Exception, "Data path cannot be found"):
                pytestplugin.rpcdata.__wrapped__()

    def test_find_path_on_windows(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            venv = pathlib.Path(tmp)
            scripts = venv / "Scripts"
            scripts.mkdir()
            (scripts / "python.EXE").write_text("")
            with mock.patch.object(pytestplugin.platform, "system", return_value="Windows"), \
                    mock.patch.dict(os.environ, {"PATHEXT": ".EXE"}, clear=False):
                found = pytestplugin.find_path(venv, "python")
        self.assertTrue(found.endswith("python.EXE"))

    def test_find_path_returns_none_when_nothing_matches(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            venv = pathlib.Path(tmp)
            (venv / "bin").mkdir()
            self.assertIsNone(pytestplugin.find_path(venv, "deltachat-rpc-server"))

    def test_remote_bob_loop_sends_none_for_an_unserializable_result(self):
        channel = mock.Mock()
        channel.receive.side_effect = [
            ("/tmp/accounts", "/tmp/venv/bin/deltachat-rpc-server", "dclogin://x"),
            "alice-vcard",
            "object()",
        ]

        def send(value):
            if not isinstance(value, (str, type(None))):
                raise TypeError("cannot serialize")
            return None

        channel.send.side_effect = send
        rpc = mock.MagicMock()
        bob = mock.Mock()
        bob.import_vcard.return_value = ["alice"]
        bob.self_contact.make_vcard.return_value = "bob-vcard"
        dc = mock.Mock()
        dc.add_account.return_value = bob
        dc.rpc.get_system_info.return_value = {"deltachat_core_version": "2.69.0"}
        module = mock.Mock()
        module.Rpc = mock.Mock(return_value=rpc)
        module.DeltaChat = mock.Mock(return_value=dc)
        with mock.patch.dict(sys.modules, {"deltachat_rpc_client": module}):
            with self.assertRaises(StopIteration):
                pytestplugin.remote_bob_loop(channel)
        self.assertIsNone(channel.send.call_args_list[-1][0][0])
        self.assertIs(type(channel.send.call_args_list[-2][0][0]), object)


class RemoteBobEval(unittest.TestCase):
    def test_the_eval_function_sends_the_expression_and_returns_the_answer(self):
        channel = mock.Mock()
        channel.receive.side_effect = ["v2.70.0", "BEGIN:VCARD", "2"]
        gateway = mock.Mock()
        gateway.remote_exec.return_value = channel
        execnet = types.SimpleNamespace(makegateway=mock.Mock(return_value=gateway))
        acf = mock.Mock()
        acf.get_credentials.return_value = ("alice@relay.example", "pw")
        alice = mock.Mock()
        alice.import_vcard.return_value = ["bob"]
        acf.get_online_account.return_value = alice
        get_env = mock.Mock(return_value=("/venv/python", "/venv/deltachat-rpc-server"))
        with mock.patch.dict(sys.modules, {"execnet": execnet}), \
                mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "relay.example"}, clear=False):
            factory = pytestplugin._remote_bob_factory(
                pathlib.Path("/tmp/remote-bob"), acf, get_env, []
            )
            account, contact, evaluate = factory("2.70.0")
        self.assertIs(account, alice)
        self.assertEqual(contact, "bob")
        self.assertTrue(evaluate.accounts_dir.endswith("account1_venv1"))
        self.assertEqual(evaluate("1 + 1"), "2")
        channel.send.assert_called_with("1 + 1")
        execnet.makegateway.assert_called_once_with("popen//python=/venv/python")


if __name__ == "__main__":
    unittest.main()
