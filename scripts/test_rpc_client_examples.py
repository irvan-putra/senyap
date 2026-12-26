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


if __name__ == "__main__":
    unittest.main()
