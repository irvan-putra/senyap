"""Offline tests for the client event loop, hooks and command parsing."""

import unittest
from unittest import mock

from deltachat_rpc_client import client as client_mod
from deltachat_rpc_client._utils import AttrDict
from deltachat_rpc_client.const import (
    COMMAND_PREFIX,
    EventType,
    SpecialContactId,
    SystemMessageType,
)
from deltachat_rpc_client.events import GroupImageChanged, NewMessage, RawEvent
from deltachat_rpc_client.client import Bot, Client


class FakeLogger:
    def __init__(self):
        self.debugs = []
        self.exceptions = []
        self.warnings = []

    def debug(self, *args):
        self.debugs.append(args)

    def exception(self, *args):
        self.exceptions.append(args)

    def warning(self, *args):
        self.warnings.append(args)


class FakeContact:
    def __init__(self, address="bot@example.org"):
        self.address = address

    def get_snapshot(self):
        return AttrDict(address=self.address)


class FakeMessage:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.seen = False

    def get_snapshot(self):
        self.snapshot["message"] = self
        return self.snapshot

    def mark_seen(self):
        self.seen = True


class FakeAccount:
    def __init__(self, events=(), messages=(), configured=True):
        self.events = list(events)
        self.messages = list(messages)
        self.configured = configured
        self.started = False
        self.transports = []
        self.configs = []
        self.self_contact = FakeContact()

    def is_configured(self):
        return self.configured

    def start_io(self):
        self.started = True

    def wait_for_event(self):
        return self.events.pop(0)

    def get_next_messages(self):
        return list(self.messages)

    def add_or_update_transport(self, params):
        self.transports.append(params)

    def set_config(self, key, value):
        self.configs.append((key, value))


def message_snapshot(
    text="hello",
    from_id=1,
    is_info=False,
    system_message_type=None,
    msg_id=7,
):
    return AttrDict(
        id=msg_id,
        text=text,
        from_id=from_id,
        is_info=is_info,
        is_bot=False,
        system_message_type=system_message_type,
        message=FakeMessage(None),
    )


class HookRegistration(unittest.TestCase):
    def test_add_and_remove_hooks(self):
        account = FakeAccount()
        c = Client(account, logger=FakeLogger())
        self.assertEqual(c._should_process_messages, 0)

        def hook(event):
            pass

        c.add_hook(hook, NewMessage)
        hook(NewMessage())
        self.assertEqual(c._should_process_messages, 1)
        c.remove_hook(hook, NewMessage)
        self.assertEqual(c._should_process_messages, 0)

    def test_non_message_filter_does_not_request_messages(self):
        c = Client(FakeAccount(), logger=FakeLogger())

        def hook(event):
            pass

        c.add_hook(hook, RawEvent)
        hook(RawEvent())
        self.assertEqual(c._should_process_messages, 0)

    def test_add_hooks_iterable(self):
        c = Client(FakeAccount(), logger=FakeLogger())
        calls = []
        c.add_hooks([(calls.append, RawEvent)])
        self.assertEqual(len(c._hooks[RawEvent]), 1)

    def test_configure_sets_config_and_transport(self):
        account = FakeAccount()
        c = Client(account, logger=FakeLogger())
        c.configure("a@example.org", "pw", displayname="A")
        self.assertEqual(account.configs, [("displayname", "A")])
        self.assertEqual(
            account.transports, [{"addr": "a@example.org", "password": "pw"}]
        )

    def test_bot_configure_sets_bot_flag(self):
        account = FakeAccount()
        b = Bot(account, logger=FakeLogger())
        b.configure("a@example.org", "pw")
        self.assertIn(("bot", "1"), account.configs)


class EventLoop(unittest.TestCase):
    def test_run_until_stops_on_until_func(self):
        event = AttrDict(kind=EventType.INFO, account=None)
        account = FakeAccount(events=[event])
        c = Client(account, logger=FakeLogger())
        seen = []

        result = c.run_until(lambda e: seen.append(e) or True)

        self.assertTrue(account.started)
        self.assertEqual(result.kind, EventType.INFO)
        self.assertIs(result.account, account)
        self.assertEqual(len(seen), 1)

    def test_process_events_stops_on_until_event(self):
        account = FakeAccount(events=[AttrDict(kind=EventType.INFO)])
        c = Client(account, logger=FakeLogger())
        event = c._process_events(until_event=EventType.INFO)
        self.assertEqual(event.kind, EventType.INFO)

    def test_incoming_message_processes_messages(self):
        snap = message_snapshot(text="hi", from_id=9)
        account = FakeAccount(
            events=[AttrDict(kind=EventType.INCOMING_MSG)], messages=[FakeMessage(snap)]
        )
        c = Client(account, logger=FakeLogger())
        c._should_process_messages = 1
        handled = []
        c._on_new_msg = handled.append
        c._process_events(until_func=lambda e: True)
        self.assertEqual(len(handled), 1)

    def test_hook_exception_is_logged(self):
        logger = FakeLogger()
        c = Client(FakeAccount(), logger=logger)

        def hook(event):
            raise ValueError("boom")

        c.add_hook(hook, RawEvent)
        c._on_event(AttrDict(kind=EventType.INFO))
        self.assertEqual(len(logger.exceptions), 1)


    def test_run_forever_uses_the_never_stopping_filter(self):
        c = Client(FakeAccount(), logger=FakeLogger())
        with mock.patch.object(c, "run_until", return_value="stopped") as run_until:
            self.assertIsNone(c.run_forever())
        never = run_until.call_args.args[0]
        self.assertFalse(never(AttrDict(kind=EventType.INFO)))

    def test_an_event_that_matches_neither_the_func_nor_the_event_keeps_the_loop_going(self):
        account = FakeAccount(
            events=[AttrDict(kind=EventType.INFO), AttrDict(kind=EventType.INCOMING_MSG)]
        )
        c = Client(account, logger=FakeLogger())
        event = c._process_events(until_event=EventType.INCOMING_MSG)
        self.assertEqual(event.kind, EventType.INCOMING_MSG)

    def test_a_hook_is_removed_with_an_event_instance(self):
        c = Client(FakeAccount(), logger=FakeLogger())
        hook = lambda event: None
        event = RawEvent()
        c.add_hook(hook, event)
        self.assertEqual(c._hooks[RawEvent], {(hook, event)})
        c.remove_hook(hook, event)
        self.assertEqual(c._hooks[RawEvent], set())


class CommandParsing(unittest.TestCase):
    def _client(self, address="bot@example.org"):
        c = Client(FakeAccount(), logger=FakeLogger())
        c.account.self_contact = FakeContact(address)
        return c

    def _parse(self, text, command="help"):
        # Hooks register the command with its prefix, as upstream's own
        # test_something.py does (NewMessage(command="/help")).
        c = self._client()
        received = []
        c.add_hook(received.append, NewMessage(command=COMMAND_PREFIX + command))
        c._on_new_msg(message_snapshot(text=COMMAND_PREFIX + text))
        return received

    def test_command_with_payload(self):
        received = self._parse("help me now")
        self.assertEqual(received[0].command, "/help")
        self.assertEqual(received[0].payload, "me now")

    def test_command_without_payload(self):
        received = self._parse("help")
        self.assertEqual(received[0].payload, "")

    def test_command_with_matching_suffix(self):
        received = self._parse("help@bot@example.org now")
        self.assertEqual(received[0].command, "/help")
        self.assertEqual(received[0].payload, "now")

    def test_command_with_other_suffix_is_ignored(self):
        received = self._parse("help@other@example.org now")
        self.assertEqual(received, [])

    def test_underscore_command_with_payload(self):
        received = self._parse("send_location 1 2", command="send_location")
        self.assertEqual(received[0].command, "/send_location")
        self.assertEqual(received[0].payload, "1 2")

    def test_unknown_command_keeps_full_text(self):
        c = self._client()
        received = []
        c.add_hook(received.append, NewMessage())
        c._on_new_msg(message_snapshot(text=COMMAND_PREFIX + "unknown thing"))
        self.assertEqual(received[0].command, "/unknown")
        self.assertEqual(received[0].payload, "thing")

    def test_info_message_is_not_parsed_as_command(self):
        c = self._client()
        received = []
        c.add_hook(received.append, NewMessage())
        c._on_new_msg(message_snapshot(text=COMMAND_PREFIX + "help", is_info=True))
        self.assertEqual(received[0].command, "")
        self.assertEqual(received[0].payload, "")


class SystemMessages(unittest.TestCase):
    def _handle(self, text, filter_cls):
        logger = FakeLogger()
        c = Client(FakeAccount(), logger=logger)
        received = []
        c.add_hook(received.append, filter_cls)
        c._handle_info_msg(message_snapshot(text=text, is_info=True))
        return received, logger

    def test_group_image_changed(self):
        received, _ = self._handle(
            "Group image changed by Alice.", GroupImageChanged
        )
        self.assertEqual(len(received), 1)
        self.assertFalse(received[0].image_deleted)

    def test_group_name_changed(self):
        received, _ = self._handle(
            'Group name changed from "old" to "new" by Alice.',
            client_mod.GroupNameChanged,
        )
        self.assertEqual(received[0].old_name, "old")

    def test_member_added(self):
        received, _ = self._handle(
            "Member Alice added by Bob.", client_mod.MemberListChanged
        )
        self.assertTrue(received[0].member_added)

    def test_unsupported_system_message_is_logged(self):
        received, logger = self._handle("something else", GroupImageChanged)
        self.assertEqual(received, [])
        self.assertEqual(len(logger.warnings), 1)


class MessageProcessing(unittest.TestCase):
    def test_self_and_device_messages_are_skipped(self):
        snaps = [
            message_snapshot(text="from me", from_id=SpecialContactId.SELF),
            message_snapshot(text="from device", from_id=SpecialContactId.DEVICE),
            message_snapshot(text="from other", from_id=9),
        ]
        messages = [FakeMessage(s) for s in snaps]
        c = Client(FakeAccount(messages=messages), logger=FakeLogger())
        c._should_process_messages = 1
        handled = []
        c._on_new_msg = handled.append
        c._process_messages()
        self.assertEqual([s.text for s in handled], ["from other"])
        self.assertTrue(all(m.seen for m in messages))

    def test_webxdc_info_message_is_skipped(self):
        snap = message_snapshot(
            text="webxdc",
            is_info=True,
            system_message_type=SystemMessageType.WEBXDC_INFO_MESSAGE,
        )
        c = Client(FakeAccount(messages=[FakeMessage(snap)]), logger=FakeLogger())
        c._should_process_messages = 1
        handled = []
        c._handle_info_msg = handled.append
        c._process_messages()
        self.assertEqual(handled, [])

    def test_an_info_message_that_is_not_webxdc_is_handled(self):
        snap = message_snapshot(text="notice", is_info=True, system_message_type="OtherMessage")
        c = Client(FakeAccount(messages=[FakeMessage(snap)]), logger=FakeLogger())
        c._should_process_messages = 1
        handled = []
        c._handle_info_msg = handled.append
        c._process_messages()
        self.assertEqual([s.text for s in handled], ["notice"])

    def test_no_message_processing_without_hooks(self):
        snap = message_snapshot(text="hi")
        message = FakeMessage(snap)
        c = Client(FakeAccount(messages=[message]), logger=FakeLogger())
        c._process_messages()
        self.assertFalse(message.seen)


if __name__ == "__main__":
    unittest.main()
