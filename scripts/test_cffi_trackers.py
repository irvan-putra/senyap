"""Offline tests for the CFFI package's trackers and Contact."""

import sys
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import tracker  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402
from deltachat.contact import Contact  # noqa: E402
from deltachat.events import FFIEvent  # noqa: E402


class FakeAccount:
    """An Account look-alike: Contact's constructor only checks the type."""

    def __init__(self, context="context"):
        self._dc_context = context
        self.removed_plugins = []

    def remove_account_plugin(self, plugin):
        self.removed_plugins.append(plugin)


def make_contact(account=None, contact_id=3):
    from deltachat.account import Account

    account = account or FakeAccount()
    proxy = mock.MagicMock(spec=Account)
    proxy._dc_context = account._dc_context
    proxy.remove_account_plugin = account.remove_account_plugin
    return Contact(proxy, contact_id), proxy


class ContactTests(unittest.TestCase):
    def setUp(self):
        self.contact, self.account = make_contact()

    def test_equality_uses_the_context_and_id(self):
        same = Contact(self.account, 3)
        other = Contact(self.account, 4)
        self.assertEqual(self.contact, same)
        self.assertNotEqual(self.contact, other)
        self.assertFalse(self.contact == None)  # noqa: E711
        self.assertTrue(self.contact != other)

    def test_repr_shows_the_address(self):
        ffi.string.return_value = b"someone@example.org"
        self.assertIn("someone@example.org", repr(self.contact))

    def test_properties_read_through_the_capi(self):
        ffi.string.return_value = b"someone@example.org"
        self.assertEqual(self.contact.addr, "someone@example.org")
        ffi.string.return_value = b"Someone"
        self.assertEqual(self.contact.name, "Someone")
        self.assertEqual(self.contact.display_name, "Someone")

    def test_last_seen_is_utc(self):
        lib.dc_contact_get_last_seen.return_value = 1000
        self.assertEqual(
            self.contact.last_seen, datetime.fromtimestamp(1000, timezone.utc)
        )

    def test_is_blocked(self):
        lib.dc_contact_is_blocked.return_value = True
        self.assertTrue(self.contact.is_blocked())


class ImexTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = tracker.ImexTracker()

    def event(self, name, data1=0, data2=0):
        self.tracker.ac_process_ffi_event(FFIEvent(name, data1, data2))

    def test_progress_event_returns_the_value(self):
        self.event("DC_EVENT_IMEX_PROGRESS", 500)
        self.assertEqual(self.tracker.wait_progress(500), 500)

    def test_progress_zero_means_failure(self):
        self.event("DC_EVENT_IMEX_PROGRESS", 0)
        self.assertIsNone(self.tracker.wait_progress(500))

    def test_progress_above_the_limit_asserts(self):
        self.event("DC_EVENT_IMEX_PROGRESS", 2000)
        with self.assertRaises(AssertionError):
            self.tracker.wait_progress(500)

    def test_an_unrelated_event_is_ignored(self):
        self.event("DC_EVENT_SOMETHING_ELSE", 5, 6)
        self.assertTrue(self.tracker._imex_events.empty())

    def test_progress_below_the_target_is_skipped(self):
        self.event("DC_EVENT_IMEX_PROGRESS", 100)
        self.event("DC_EVENT_IMEX_PROGRESS", 500)
        self.assertEqual(self.tracker.wait_progress(500), 500)

    def test_finish_skips_a_progress_event_that_is_not_the_end(self):
        self.event("DC_EVENT_IMEX_PROGRESS", 500)
        self.event("DC_EVENT_IMEX_PROGRESS", 1000)
        self.assertEqual(self.tracker.wait_finish(), [])

    def test_file_written_events_are_collected(self):
        self.event("DC_EVENT_IMEX_FILE_WRITTEN", 0, "/tmp/a")
        self.event("DC_EVENT_IMEX_PROGRESS", 1000)
        self.assertEqual(self.tracker.wait_finish(), ["/tmp/a"])

    def test_finish_raises_when_the_export_fails(self):
        self.event("DC_EVENT_IMEX_FILE_WRITTEN", 0, "/tmp/a")
        self.event("DC_EVENT_IMEX_PROGRESS", 0)
        with self.assertRaises(tracker.ImexFailed):
            self.tracker.wait_finish()


class ConfigureTrackerTests(unittest.TestCase):
    def setUp(self):
        self.account = FakeAccount()
        self.tracker = tracker.ConfigureTracker(self.account)

    def event(self, name, data1=0, data2=0):
        self.tracker.ac_process_ffi_event(FFIEvent(name, data1, data2))

    def test_connection_events_set_the_flags(self):
        self.event("DC_EVENT_SMTP_CONNECTED")
        self.event("DC_EVENT_IMAP_CONNECTED")
        self.assertTrue(self.tracker._smtp_finished.is_set())
        self.assertTrue(self.tracker._imap_finished.is_set())
        self.assertIsNone(self.tracker.wait_smtp_connected())
        self.assertIsNone(self.tracker.wait_imap_connected())

    def test_progress_is_queued(self):
        self.event("DC_EVENT_CONFIGURE_PROGRESS", 300)
        self.assertIsNone(self.tracker.wait_progress(300))

    def test_an_unrelated_event_is_recorded_but_ignored(self):
        self.event("DC_EVENT_SOMETHING_ELSE")
        self.assertEqual(self.tracker._ffi_events[-1].name, "DC_EVENT_SOMETHING_ELSE")

    def test_progress_skips_values_that_are_not_the_one_asked_for(self):
        self.event("DC_EVENT_CONFIGURE_PROGRESS", 300)
        self.event("DC_EVENT_CONFIGURE_PROGRESS", 500)
        self.assertIsNone(self.tracker.wait_progress(500))

    def test_progress_without_a_value_returns_on_the_first_event(self):
        self.event("DC_EVENT_CONFIGURE_PROGRESS", 300)
        self.assertIsNone(self.tracker.wait_progress())

    def test_completed_success_calls_the_hook_and_removes_the_plugin(self):
        self.tracker._gm = mock.MagicMock()
        self.tracker.ac_configure_completed(True)
        self.tracker._gm.hook.dc_account_extra_configure.assert_called_once_with(
            account=self.account
        )
        self.assertEqual(self.account.removed_plugins, [self.tracker])
        self.assertIsNone(self.tracker.wait_finish())

    def test_completed_failure_raises_with_the_events(self):
        self.event("DC_EVENT_CONFIGURE_PROGRESS", 300)
        self.tracker.ac_configure_completed(False)
        with self.assertRaises(tracker.ConfigureFailed):
            self.tracker.wait_finish()


class ContactCalls(unittest.TestCase):
    def setUp(self):
        from deltachat.account import Account
        from deltachat.contact import Contact
        from deltachat.capi import lib as _lib

        _lib.reset_mock()
        account = Account.__new__(Account)
        account._dc_context = ffi.CData()
        self.lib = _lib
        self.contact = Contact(account, 4)
        ffi.string.return_value = b"info"

    def test_blocking(self):
        self.contact.set_blocked()
        self.lib.dc_block_contact.assert_called_with(self.contact.account._dc_context, 4, True)
        self.contact.block()
        self.lib.dc_block_contact.assert_called_with(self.contact.account._dc_context, 4, True)
        self.contact.unblock()
        self.lib.dc_block_contact.assert_called_with(self.contact.account._dc_context, 4, False)

    def test_profile_image(self):
        self.lib.dc_contact_get_profile_image.return_value = ffi.CData()
        self.assertEqual(self.contact.get_profile_image(), "info")
        self.lib.dc_contact_get_profile_image.return_value = ffi.NULL
        self.assertIsNone(self.contact.get_profile_image())

    def test_vcard_status_and_chat(self):
        self.lib.dc_make_vcard.return_value = ffi.CData()
        self.assertEqual(self.contact.make_vcard(), "info")
        self.lib.dc_contact_get_status.return_value = ffi.CData()
        self.assertEqual(self.contact.status, "info")
        self.lib.dc_create_chat_by_contact_id.return_value = 7
        with mock.patch.object(self.lib, "DC_CHAT_ID_LAST_SPECIAL", 0):
            self.assertEqual(self.contact.create_chat().id, 7)
            self.assertEqual(self.contact.get_chat().id, 7)


if __name__ == "__main__":
    unittest.main()
