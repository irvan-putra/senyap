"""Offline tests for the CFFI package's event helpers."""

import sys
import types
import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import events  # noqa: E402
from deltachat.events import FFIEvent, FFIEventLogger, FFIEventTracker  # noqa: E402


class FakeAccount:
    def __init__(self, connectivity="connectivity-connected", messages=None):
        self.connectivity = connectivity
        self.messages = messages or {}
        self.logged = []

    def get_config(self, key):
        return "account-name"

    def log(self, message):
        self.logged.append(message)

    def get_connectivity(self):
        return self.connectivity

    def get_message_by_id(self, message_id):
        return self.messages[message_id]


class EventText(unittest.TestCase):
    def test_info_warning_and_error(self):
        self.assertEqual(str(FFIEvent("DC_EVENT_INFO", 0, "hi")), "INFO hi")
        self.assertEqual(str(FFIEvent("DC_EVENT_WARNING", 0, "hi")), "WARNING hi")
        self.assertEqual(str(FFIEvent("DC_EVENT_ERROR", 0, "hi")), "ERROR hi")

    def test_other_events_show_both_fields(self):
        text = str(FFIEvent("DC_EVENT_INCOMING_MSG", 1, 2))
        self.assertIn("DC_EVENT_INCOMING_MSG", text)
        self.assertIn("data1=1", text)
        self.assertIn("data2=2", text)

    def test_event_name_lookup_reads_the_map(self):
        mapping = events.get_dc_event_name.__defaults__[0]
        mapping.clear()
        mapping[42] = "DC_EVENT_INFO"
        self.assertEqual(events.get_dc_event_name(42), "DC_EVENT_INFO")

    def test_the_name_map_is_built_from_the_constants_when_it_is_empty(self):
        from deltachat import const

        mapping = events.get_dc_event_name.__defaults__[0]
        mapping.clear()
        try:
            self.assertEqual(events.get_dc_event_name(const.DC_EVENT_INFO), "DC_EVENT_INFO")
        finally:
            mapping.clear()

    def test_event_name_lookup_raises_for_an_unknown_number(self):
        mapping = events.get_dc_event_name.__defaults__[0]
        mapping.clear()
        with self.assertRaises(KeyError):
            events.get_dc_event_name(-12345)


class Logger(unittest.TestCase):
    def test_logger_uses_the_displayname(self):
        account = FakeAccount()
        logger = FFIEventLogger(account, init_time=0)
        self.assertEqual(logger.logid, "account-name")
        self.assertEqual(logger.init_time, 0)
        logger.ac_process_ffi_event(FFIEvent("DC_EVENT_INFO", 0, "text"))
        self.assertEqual(account.logged, ["INFO text"])

    def test_logger_takes_an_explicit_logid(self):
        logger = FFIEventLogger(FakeAccount(), logid="mine")
        self.assertEqual(logger.logid, "mine")


class Tracker(unittest.TestCase):
    def setUp(self):
        self.account = FakeAccount()
        self.tracker = FFIEventTracker(self.account, timeout=1)

    def push(self, name, data1=0, data2=0):
        self.tracker.ac_process_ffi_event(FFIEvent(name, data1, data2))

    def test_get_returns_the_next_event(self):
        self.push("DC_EVENT_INFO", 0, "hi")
        self.assertEqual(self.tracker.get().name, "DC_EVENT_INFO")

    def test_get_raises_on_error_events(self):
        self.push("DC_EVENT_ERROR", 0, "boom")
        with self.assertRaises(ValueError):
            self.tracker.get()
        self.push("DC_EVENT_ERROR", 0, "boom")
        self.assertEqual(self.tracker.get(check_error=False).name, "DC_EVENT_ERROR")

    def test_consume_events_empties_the_queue(self):
        self.push("DC_EVENT_INFO")
        self.push("DC_EVENT_INFO")
        self.tracker.consume_events()
        self.assertTrue(self.tracker._event_queue.empty())

    def test_set_timeout(self):
        self.tracker.set_timeout(5)
        self.assertEqual(self.tracker._timeout, 5)

    def test_get_matching_skips_other_events(self):
        self.push("DC_EVENT_INFO")
        self.push("DC_EVENT_INCOMING_MSG", 1, 2)
        self.assertEqual(self.tracker.get_matching("DC_EVENT_INCOMING_MSG").data2, 2)

    def test_get_info_contains(self):
        self.push("DC_EVENT_INFO", 0, "nothing here")
        self.push("DC_EVENT_INFO", 0, "wanted value")
        self.assertEqual(self.tracker.get_info_contains("wanted").data2, "wanted value")

    def test_get_info_regex_groups(self):
        self.push("DC_EVENT_INFO", 0, "dc_get_archives took 12 ms")
        self.assertEqual(
            self.tracker.get_info_regex_groups(r"dc_get_archives took (\d+) ms"), ("12",)
        )

    def test_wait_for_connectivity_returns_when_reached(self):
        self.account.connectivity = "connectivity-connected"
        self.assertIsNone(self.tracker.wait_for_connectivity("connectivity-connected"))

    def test_wait_for_connectivity_waits_for_an_event(self):
        self.account.connectivity = "connectivity-disconnected"
        self.push("DC_EVENT_CONNECTIVITY_CHANGED")

        def reached(_timeout=None):
            self.account.connectivity = "connectivity-connected"
            raise IndexError("done")

        self.tracker.get_matching = reached
        with self.assertRaises(IndexError):
            self.tracker.wait_for_connectivity("connectivity-connected")

    def test_wait_for_connectivity_change(self):
        self.account.connectivity = "b"
        self.assertIsNone(self.tracker.wait_for_connectivity_change("a", "b"))

    def test_wait_for_connectivity_change_waits_when_nothing_changed_yet(self):
        self.account.connectivity = "a"
        asked = []

        def matching(name, **_kwargs):
            asked.append(name)
            self.account.connectivity = "b"
            return mock.Mock()

        self.tracker.get_matching = matching
        self.assertIsNone(self.tracker.wait_for_connectivity_change("a", "b"))
        self.assertEqual(asked, ["DC_EVENT_CONNECTIVITY_CHANGED"])

    def test_wait_for_connectivity_change_raises_on_unexpected(self):
        self.account.connectivity = "c"
        with self.assertRaises(Exception):
            self.tracker.wait_for_connectivity_change("a", "b")

    def test_ensure_event_not_queued(self):
        self.push("DC_EVENT_INFO")
        self.tracker.ensure_event_not_queued("DC_EVENT_ERROR")
        self.push("DC_EVENT_ERROR")
        with self.assertRaises(AssertionError):
            self.tracker.ensure_event_not_queued("DC_EVENT_ERROR")

    def test_securejoin_progress_waiters(self):
        self.push("DC_EVENT_SECUREJOIN_INVITER_PROGRESS", 0, 1000)
        self.assertIsNone(self.tracker.wait_securejoin_inviter_progress(1000))
        self.push("DC_EVENT_SECUREJOIN_JOINER_PROGRESS", 0, 1000)
        self.assertIsNone(self.tracker.wait_securejoin_joiner_progress(1000))

    def test_info_regex_groups_skips_a_line_that_does_not_match(self):
        self.push("DC_EVENT_INFO", 0, "nothing here")
        self.push("DC_EVENT_INFO", 0, "value 7")
        self.assertEqual(self.tracker.get_info_regex_groups(r"value (\d+)"), ("7",))

    def test_securejoin_waiters_skip_progress_below_the_target(self):
        self.push("DC_EVENT_SECUREJOIN_INVITER_PROGRESS", 0, 100)
        self.push("DC_EVENT_SECUREJOIN_INVITER_PROGRESS", 0, 1000)
        self.assertIsNone(self.tracker.wait_securejoin_inviter_progress(1000))
        self.push("DC_EVENT_SECUREJOIN_JOINER_PROGRESS", 0, 100)
        self.push("DC_EVENT_SECUREJOIN_JOINER_PROGRESS", 0, 1000)
        self.assertIsNone(self.tracker.wait_securejoin_joiner_progress(1000))

    def test_idle_inbox_ready(self):
        self.push("DC_EVENT_IMAP_INBOX_IDLE")
        self.assertIsNone(self.tracker.wait_idle_inbox_ready())

    def test_next_message_helpers(self):
        message = mock.Mock(id=7)
        message.chat.id = 3
        self.account.messages[7] = message
        self.push("DC_EVENT_INCOMING_MSG", 3, 7)
        self.assertIs(self.tracker.wait_next_incoming_message(), message)
        self.push("DC_EVENT_MSGS_CHANGED", 3, 7)
        self.assertIs(self.tracker.wait_next_messages_changed(), message)
        self.push("DC_EVENT_MSGS_CHANGED", 3, 0)
        self.assertIsNone(self.tracker.wait_next_messages_changed())
        self.push("DC_EVENT_REACTIONS_CHANGED", 3, 7)
        self.assertIs(self.tracker.wait_next_reactions_changed(), message)

    def test_wait_msg_delivered(self):
        message = mock.Mock(id=7, is_out_delivered=mock.Mock(return_value=True))
        message.chat.id = 3
        self.push("DC_EVENT_MSG_DELIVERED", 3, 7)
        self.assertIsNone(self.tracker.wait_msg_delivered(message))


class LoggerLineTests(unittest.TestCase):
    def setUp(self):
        self.account = FakeAccount()
        self.logger = FFIEventLogger(self.account, logid="lid", init_time=0)

    def test_main_thread_line(self):
        with mock.patch.object(events.threading, "current_thread") as thread, \
                mock.patch.object(events.time, "time", return_value=1.5), \
                mock.patch("builtins.print") as printed:
            thread.return_value.name = "MainThread"
            self.logger.ac_log_line("hello")
        text = printed.call_args[0][0]
        self.assertIn("MAIN-lid", text)
        self.assertIn("hello", text)

    def test_a_worker_thread_line_is_named_after_the_thread(self):
        with mock.patch.object(events.threading, "current_thread") as thread, \
                mock.patch("builtins.print") as printed:
            thread.return_value.name = "worker"
            self.logger.ac_log_line("hello")
        self.assertIn("worker", printed.call_args[0][0])

    def test_no_colour_outside_posix(self):
        with mock.patch.object(events.os, "name", "nt"), \
                mock.patch("builtins.print") as printed:
            self.logger.ac_log_line("DC_EVENT_ERROR boom")
        self.assertNotIn("\033[91m", printed.call_args[0][0])

    def test_warning_and_error_are_coloured_on_posix(self):
        with mock.patch.object(events.os, "name", "posix"), \
                mock.patch.object(events.time, "time", return_value=0), \
                mock.patch("builtins.print") as printed:
            self.logger.ac_log_line("DC_EVENT_WARNING boom")
            self.assertIn("\033[93m", printed.call_args[0][0])
            self.logger.ac_log_line("DC_EVENT_ERROR boom")
            self.assertIn("\033[91m", printed.call_args[0][0])

    def test_a_logger_without_a_logid(self):
        logger = FFIEventLogger(self.account, init_time=0)
        logger.logid = None
        with mock.patch("builtins.print") as printed:
            logger.ac_log_line("plain")
        self.assertNotIn("-None", printed.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
