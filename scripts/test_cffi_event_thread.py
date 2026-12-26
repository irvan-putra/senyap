"""Offline tests for the CFFI package's event thread, with a stand-in capi."""

import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import events  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402
from deltachat.events import EventThread, FFIEvent  # noqa: E402


class FakeAccount:
    def __init__(self):
        self._dc_context = ffi.CData()
        self._pm = mock.MagicMock()
        self.logged = []
        self.messages = {}
        self.chats = {}

    def log(self, message):
        self.logged.append(message)

    def get_message_by_id(self, message_id):
        return self.messages.get(message_id)

    def get_chat_by_id(self, chat_id):
        return self.chats[chat_id]


def make_thread(account=None):
    account = account or FakeAccount()
    with mock.patch.object(events.threading.Thread, "start"):
        thread = EventThread(account)
    return thread, account


class ThreadTests(unittest.TestCase):
    def setUp(self):
        lib.reset_mock()
        lib.dc_get_next_event.side_effect = None
        self.thread, self.account = make_thread()

    def test_log_execution(self):
        with self.thread.log_execution("WORK"):
            pass
        self.assertEqual(self.account.logged, ["WORK START", "WORK FINISHED"])

    def test_shutdown_flag_and_wait(self):
        self.assertFalse(self.thread._marked_for_shutdown)
        self.thread.mark_shutdown()
        self.assertTrue(self.thread._marked_for_shutdown)
        with mock.patch.object(self.thread, "join") as join:
            self.assertIsNone(self.thread.wait(timeout=0))
        join.assert_called_once_with(timeout=0)
        with mock.patch.object(
            events.threading, "current_thread", return_value=self.thread
        ), mock.patch.object(self.thread, "join") as join:
            self.thread.wait()
        join.assert_not_called()

    def test_run_stops_at_a_null_event(self):
        lib.dc_get_next_event.return_value = ffi.NULL
        self.thread.run()
        self.assertIn("EVENT THREAD START", self.account.logged)

    def test_run_processes_one_event(self):
        events.get_dc_event_name.__defaults__[0][42] = "DC_EVENT_INFO"
        lib.dc_get_next_event.side_effect = ["event", ffi.NULL]
        lib.dc_event_get_id.return_value = 42
        lib.dc_event_has_string_data.return_value = 1
        lib.dc_event_get_data2_str.return_value = ffi.CData()
        ffi.string.return_value = b"text"
        self.thread.run()
        self.account._pm.hook.ac_process_ffi_event.assert_called_once()
        lib.dc_event_unref.assert_called_once_with("event")

    def test_swallow_and_log_exception(self):
        with self.thread.swallow_and_log_exception("FAILED"):
            raise ValueError("boom")
        self.assertIn("FAILED", self.account.logged[-1])
        self.assertIn("boom", self.account.logged[-1])

    def test_swallow_keeps_the_thread_running(self):
        lib.dc_get_next_event.side_effect = [RuntimeError("broken"), ffi.NULL]
        self.thread.run()
        self.assertTrue(
            any("Unexpected error in event thread" in line for line in self.account.logged)
        )

    def test_process_event_with_integer_data(self):
        events.get_dc_event_name.__defaults__[0][43] = "DC_EVENT_IMAP_INBOX_IDLE"
        lib.dc_event_get_id.return_value = 43
        lib.dc_event_has_string_data.return_value = 0
        lib.dc_event_get_data2_int.return_value = 7
        self.thread._process_event("event")
        kwargs = self.account._pm.hook.ac_process_ffi_event.call_args[1]
        self.assertEqual(kwargs["ffi_event"].data2, 7)

    def test_run_returns_at_once_when_shutdown_is_already_marked(self):
        self.thread._marked_for_shutdown = True
        self.assertIsNone(self.thread.run())

    def test_process_event_swallows_hook_errors(self):
        events.get_dc_event_name.__defaults__[0][44] = "DC_EVENT_INFO"
        lib.dc_event_get_id.return_value = 44
        self.account._pm.hook.ac_process_ffi_event.side_effect = RuntimeError("hook")
        self.thread._process_event("event")
        self.assertIn("ac_process_ffi_event", self.account.logged[-1])


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.thread, self.account = make_thread()

    def mapped(self, event):
        return list(self.thread._map_ffi_event(event))

    def test_configure_progress_success_and_failure(self):
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_CONFIGURE_PROGRESS", 1000, "done")),
            [("ac_configure_completed", {"success": True, "comment": "done"})],
        )
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_CONFIGURE_PROGRESS", 0, "failed")),
            [("ac_configure_completed", {"success": False, "comment": "failed"})],
        )
        self.assertEqual(self.mapped(FFIEvent("DC_EVENT_CONFIGURE_PROGRESS", 500, "")), [])

    def test_events_about_a_message_that_is_gone_report_nothing(self):
        for name, data1, data2 in (
            ("DC_EVENT_MSGS_CHANGED", 0, 99),
            ("DC_EVENT_REACTIONS_CHANGED", 1, 99),
            ("DC_EVENT_MSG_DELIVERED", 0, 99),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.mapped(FFIEvent(name, data1, data2)), [])

    def test_a_changed_message_that_is_neither_outgoing_nor_fresh_is_not_reported(self):
        message = mock.Mock()
        message.is_outgoing.return_value = False
        message.is_in_fresh.return_value = False
        self.account.messages[5] = message
        self.assertEqual(self.mapped(FFIEvent("DC_EVENT_MSGS_CHANGED", 0, 5)), [])

    def test_incoming_message(self):
        message = mock.Mock()
        self.account.messages[4] = message
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_INCOMING_MSG", 1, 4)),
            [("ac_incoming_message", {"message": message})],
        )
        self.assertEqual(self.mapped(FFIEvent("DC_EVENT_INCOMING_MSG", 1, 99)), [])

    def test_msgs_changed_outgoing_and_incoming(self):
        outgoing = mock.Mock()
        outgoing.is_outgoing.return_value = True
        incoming = mock.Mock()
        incoming.is_outgoing.return_value = False
        incoming.is_in_fresh.return_value = True
        self.account.messages[1] = outgoing
        self.account.messages[2] = incoming
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_MSGS_CHANGED", 1, 1)),
            [("ac_outgoing_message", {"message": outgoing})],
        )
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_MSGS_CHANGED", 1, 2)),
            [("ac_incoming_message", {"message": incoming})],
        )
        self.assertEqual(self.mapped(FFIEvent("DC_EVENT_MSGS_CHANGED", 1, 0)), [])

    def test_reactions_and_delivered(self):
        message = mock.Mock()
        self.account.messages[5] = message
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_REACTIONS_CHANGED", 1, 5)),
            [("ac_reactions_changed", {"message": message})],
        )
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_MSG_DELIVERED", 1, 5)),
            [("ac_message_delivered", {"message": message})],
        )

    def test_chat_modified(self):
        chat = mock.Mock()
        self.account.chats[3] = chat
        self.assertEqual(
            self.mapped(FFIEvent("DC_EVENT_CHAT_MODIFIED", 3, 0)),
            [("ac_chat_modified", {"chat": chat})],
        )

    def test_unknown_event_maps_to_nothing(self):
        self.assertEqual(self.mapped(FFIEvent("DC_EVENT_SOMETHING_ELSE", 1, 2)), [])


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.thread, self.account = make_thread()

    def test_mapped_events_call_their_hooks(self):
        events.get_dc_event_name.__defaults__[0][45] = "DC_EVENT_CHAT_MODIFIED"
        lib.dc_event_get_id.return_value = 45
        lib.dc_event_has_string_data.return_value = 0
        lib.dc_event_get_data2_int.return_value = 0
        chat = mock.Mock()
        self.account.chats[3] = chat
        lib.dc_event_get_data1_int.return_value = 3
        self.thread._process_event("event")
        self.account._pm.hook.ac_chat_modified.assert_called_once_with(chat=chat)

    def test_a_failing_mapped_hook_is_logged(self):
        events.get_dc_event_name.__defaults__[0][46] = "DC_EVENT_CHAT_MODIFIED"
        lib.dc_event_get_id.return_value = 46
        lib.dc_event_get_data1_int.return_value = 3
        self.account.chats[3] = mock.Mock()
        self.account._pm.hook.ac_chat_modified.side_effect = RuntimeError("hook")
        self.thread._process_event("event")
        self.assertTrue(any("ac_chat_modified" in line for line in self.account.logged))


if __name__ == "__main__":
    unittest.main()
