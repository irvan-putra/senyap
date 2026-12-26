"""Tests for the three Delta Chat client examples.

They are the smallest thing a person copies to start a bot, and nothing runs
them. Each is loaded by path, its hooks are called with stand-in events, and its
`main` runs against a mocked client, so the branches inside them are measured.
"""

import importlib.util
import io
import logging
import pathlib
import runpy
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
EXAMPLES = REPO / "deltachat-rpc-client" / "examples"


def load(name):
    path = EXAMPLES / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"example_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def quiet(case):
    """Silence the three log levels for one test, and hand back the stand-ins."""
    case.addCleanup(mock.patch.stopall)
    return (
        mock.patch.object(logging, "info").start(),
        mock.patch.object(logging, "warning").start(),
        mock.patch.object(logging, "error").start(),
    )


class EchoBot(unittest.TestCase):
    def setUp(self):
        self.module = load("echobot")

    def test_an_event_is_printed(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.module.log_event("event")
        self.assertIn("event", out.getvalue())

    def test_a_new_message_is_echoed_into_its_chat(self):
        event = mock.Mock()
        event.message_snapshot.text = "hi"
        self.module.echo(event)
        event.message_snapshot.chat.send_text.assert_called_once_with("hi")

    def test_the_program_runs_the_bot(self):
        argv = sys.argv
        sys.argv = ["echobot.py"]
        try:
            with mock.patch("deltachat_rpc_client.run_bot_cli") as run:
                runpy.run_path(str(EXAMPLES / "echobot.py"), run_name="__main__")
        finally:
            sys.argv = argv
        run.assert_called_once()


class AdvancedEchoBot(unittest.TestCase):
    def setUp(self):
        self.module = load("echobot_advanced")
        self.info, self.warning, self.error = quiet(self)

    def event(self, **attributes):
        event = mock.Mock()
        for name, value in attributes.items():
            setattr(event, name, value)
        return event

    def test_an_info_event_is_logged_at_info(self):
        self.module.log_event(self.event(kind=self.module.EventType.INFO, msg="started"))
        self.info.assert_called_once()

    def test_a_warning_event_is_logged_at_warning(self):
        self.module.log_event(self.event(kind=self.module.EventType.WARNING, msg="careful"))
        self.warning.assert_called_once()

    def test_an_other_event_is_not_logged(self):
        self.module.log_event(self.event(kind="something else", msg="quiet"))
        self.info.assert_not_called()
        self.warning.assert_not_called()

    def test_an_error_event_is_logged_at_error(self):
        self.module.log_error(self.event(msg="broken"))
        self.error.assert_called_once()

    def test_a_member_added_and_removed_are_both_reported(self):
        self.module.on_memberlist_changed(self.event(member="a", member_added=True))
        self.module.on_memberlist_changed(self.event(member="b", member_added=False))
        self.assertEqual(self.info.call_count, 2)

    def test_a_group_image_deleted_and_changed_are_both_reported(self):
        self.module.on_group_image_changed(self.event(image_deleted=True))
        self.module.on_group_image_changed(self.event(image_deleted=False))
        self.assertEqual(self.info.call_count, 2)

    def test_a_group_rename_is_reported(self):
        self.module.on_group_name_changed(self.event(old_name="old"))
        self.info.assert_called_once()

    def test_a_message_with_text_or_a_file_is_echoed(self):
        event = self.event()
        event.message_snapshot.text = "hi"
        event.message_snapshot.file = None
        self.module.echo(event)
        event.message_snapshot.chat.send_message.assert_called_once_with(text="hi", file=None)

    def test_an_empty_message_is_not_echoed(self):
        event = self.event()
        event.message_snapshot.text = ""
        event.message_snapshot.file = None
        self.module.echo(event)
        event.message_snapshot.chat.send_message.assert_not_called()

    def test_the_help_command_answers(self):
        event = self.event()
        self.module.help_command(event)
        event.message_snapshot.chat.send_text.assert_called_once()

    def run_main(self, configured):
        rpc = mock.MagicMock()
        deltachat = mock.Mock()
        deltachat.get_system_info.return_value = mock.Mock(deltachat_core_version="2.70.0")
        deltachat.get_all_accounts.return_value = [mock.Mock()]
        bot = mock.Mock()
        bot.is_configured.return_value = configured
        argv = sys.argv
        sys.argv = ["echobot_advanced.py", "a@b", "secret"]
        try:
            with mock.patch.object(self.module, "Rpc", return_value=rpc), \
                    mock.patch.object(self.module, "DeltaChat", return_value=deltachat), \
                    mock.patch.object(self.module, "Bot", return_value=bot), \
                    mock.patch.object(self.module, "Thread") as thread:
                self.module.main()
        finally:
            sys.argv = argv
        return deltachat, bot, thread

    def test_a_configured_bot_is_not_configured_again(self):
        deltachat, bot, thread = self.run_main(configured=True)
        thread.assert_not_called()
        bot.run_forever.assert_called_once_with()

    def test_an_unconfigured_bot_is_configured_in_a_thread(self):
        _, bot, thread = self.run_main(configured=False)
        thread.assert_called_once()
        thread.return_value.start.assert_called_once_with()
        bot.run_forever.assert_called_once_with()


class AdvancedGuard(unittest.TestCase):
    def test_the_program_configures_logging_and_runs(self):
        path = EXAMPLES / "echobot_advanced.py"
        source = path.read_text()
        start = source.index('if __name__ == "__main__":')
        guard = "\n" * source[:start].count("\n") + source[start:]
        main = mock.Mock()
        with mock.patch("logging.basicConfig") as basic:
            exec(compile(guard, str(path), "exec"), {"__name__": "__main__", "main": main, "logging": logging})
        basic.assert_called_once()
        main.assert_called_once_with()


class EchoBotWithoutHooks(unittest.TestCase):
    """The example that loops over events itself instead of registering hooks."""

    def setUp(self):
        self.module = load("echobot_no_hooks")
        self.info, self.warning, self.error = quiet(self)

    def event(self, kind, msg="", msg_id=1):
        event = mock.MagicMock()
        event.kind = kind
        event.msg_id = msg_id
        event.__getitem__.side_effect = {"msg": msg}.__getitem__
        return event

    def incoming(self, from_id=9, is_bot=False, is_info=False, text="hi"):
        snapshot = mock.Mock()
        snapshot.from_id = from_id
        snapshot.is_bot = is_bot
        snapshot.is_info = is_info
        snapshot.text = text
        message = mock.Mock()
        message.get_snapshot.return_value = snapshot
        return message, snapshot

    def run_main(self, *, accounts=None, configured=False, events=(), messages=None):
        rpc = mock.MagicMock()
        deltachat = mock.Mock()
        deltachat.get_system_info.return_value = {"deltachat_core_version": "2.70.0"}
        account = mock.Mock()
        account.is_configured.return_value = configured
        account.get_qr_code.return_value = "qr"
        deltachat.get_all_accounts.return_value = list(accounts or [])
        deltachat.add_account.return_value = account
        # The loop ends when the events run out: the next call raises
        # StopIteration, which is what a finite list means here.
        account.wait_for_event.side_effect = list(events)
        account.get_message_by_id.side_effect = (messages or {}).__getitem__
        previous = sys.argv
        sys.argv = ["echobot_no_hooks.py", "a@b", "secret"]
        try:
            with mock.patch.object(self.module, "Rpc", return_value=rpc), \
                    mock.patch.object(self.module, "DeltaChat", return_value=deltachat):
                with self.assertRaises(StopIteration):
                    self.module.main()
        finally:
            sys.argv = previous
        return deltachat, account

    def test_an_account_that_is_not_configured_is_configured_from_the_command_line(self):
        _, account = self.run_main()
        account.add_or_update_transport.assert_called_once_with({"addr": "a@b", "password": "secret"})
        account.start_io.assert_not_called()

    def test_a_configured_account_is_started_and_not_configured_again(self):
        deltachat, account = self.run_main(configured=True)
        deltachat.start_io.assert_called_once_with()
        account.add_or_update_transport.assert_not_called()

    def test_an_existing_account_is_used_before_a_new_one_is_added(self):
        existing = mock.Mock()
        existing.is_configured.return_value = True
        existing.get_qr_code.return_value = "qr"
        existing.wait_for_event.side_effect = StopIteration
        deltachat, _ = self.run_main(accounts=[existing], configured=True)
        deltachat.add_account.assert_not_called()
        deltachat.start_io.assert_called_once_with()

    def test_a_first_run_adds_an_account(self):
        deltachat, _ = self.run_main(configured=True)
        deltachat.add_account.assert_called_once_with()

    def test_each_event_kind_goes_to_its_log_level(self):
        self.run_main(
            configured=True,
            events=[
                self.event(self.module.EventType.INFO, msg="started"),
                self.event(self.module.EventType.WARNING, msg="careful"),
                self.event(self.module.EventType.ERROR, msg="broken"),
                self.event("SomethingElse", msg="quiet"),
            ],
        )
        self.info.assert_any_call("started")
        self.warning.assert_called_once_with("careful")
        self.error.assert_called_once_with("broken")

    def test_a_plain_message_is_echoed_into_its_chat_and_marked_seen(self):
        message, snapshot = self.incoming()
        self.run_main(
            configured=True,
            events=[self.event(self.module.EventType.INCOMING_MSG)],
            messages={1: message},
        )
        snapshot.chat.send_text.assert_called_once_with("hi")
        snapshot.message.mark_seen.assert_called_once_with()

    def test_a_message_from_self_a_bot_or_a_system_notice_is_not_echoed(self):
        for from_id, is_bot, is_info in (
            (self.module.SpecialContactId.SELF, False, False),
            (9, True, False),
            (9, False, True),
        ):
            with self.subTest(from_id=from_id, is_bot=is_bot, is_info=is_info):
                message, snapshot = self.incoming(from_id=from_id, is_bot=is_bot, is_info=is_info)
                self.run_main(
                    configured=True,
                    events=[self.event(self.module.EventType.INCOMING_MSG)],
                    messages={1: message},
                )
                snapshot.chat.send_text.assert_not_called()
                snapshot.message.mark_seen.assert_called_once_with()


class EchoBotWithoutHooksGuard(unittest.TestCase):
    def test_the_program_configures_logging_and_runs(self):
        path = EXAMPLES / "echobot_no_hooks.py"
        source = path.read_text()
        start = source.index('if __name__ == "__main__":')
        guard = "\n" * source[:start].count("\n") + source[start:]
        main = mock.Mock()
        with mock.patch("logging.basicConfig") as basic:
            exec(compile(guard, str(path), "exec"), {"__name__": "__main__", "main": main, "logging": logging})
        basic.assert_called_once_with(level=logging.INFO)
        main.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
