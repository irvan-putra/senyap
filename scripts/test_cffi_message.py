"""Offline tests for the CFFI package's Message, with a stand-in capi."""

import json
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import const  # noqa: E402
from deltachat.account import Account  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402
from deltachat.message import Message  # noqa: E402


def make_account():
    account = Account.__new__(Account)
    account._dc_context = ffi.CData()
    account.remove_account_plugin = mock.Mock()
    return account


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        lib.dc_msg_get_id.return_value = 7
        self.dc_msg = ffi.CData()
        self.message = Message(self.account, self.dc_msg)
        ffi.string.return_value = b"text"

    def test_equality_and_id(self):
        other_pointer = ffi.CData()
        lib.dc_msg_get_id.side_effect = (
            lambda pointer: 7 if pointer is self.dc_msg else 8
        )
        self.assertEqual(self.message, Message(self.account, self.dc_msg))
        self.assertNotEqual(self.message, Message(self.account, other_pointer))
        lib.dc_msg_get_id.side_effect = None
        lib.dc_msg_get_id.return_value = 7
        self.assertFalse(self.message == None)  # noqa: E711
        self.assertEqual(self.message.id, 7)

    def test_text_and_html(self):
        self.assertEqual(self.message.text, "text")
        self.message.set_text("new")
        lib.dc_msg_set_text.assert_called_once_with(self.dc_msg, b"new")
        self.assertEqual(self.message.html, "text")
        lib.dc_get_msg_html.return_value = ffi.NULL
        self.assertEqual(self.message.html, "")
        lib.dc_msg_has_html.return_value = True
        self.assertTrue(self.message.has_html())
        self.message.set_html("<b>x</b>")
        lib.dc_msg_set_html.assert_called_once_with(self.dc_msg, b"<b>x</b>")

    def test_files(self):
        self.assertEqual(self.message.filename, "text")
        self.assertEqual(self.message.basename, "text")
        self.assertEqual(self.message.filemime, "text")
        with self.assertRaises(ValueError):
            self.message.set_file("/nonexistent/file")
        with mock.patch("os.path.exists", return_value=True):
            self.message.set_file("/tmp/file")
        lib.dc_msg_set_file_and_deduplicate.assert_called_once()

    def test_flags(self):
        lib.dc_msg_is_info.return_value = 1
        lib.dc_msg_get_showpadlock.return_value = 0
        lib.dc_msg_is_bot.return_value = 1
        lib.dc_msg_is_forwarded.return_value = 0
        self.assertTrue(self.message.is_system_message())
        self.assertFalse(self.message.is_encrypted())
        self.assertTrue(self.message.is_bot())
        self.assertFalse(self.message.is_forwarded())

    def test_texts(self):
        self.assertEqual(self.message.get_message_info(), "text")
        self.assertEqual(self.message.get_summarytext(40), "text")
        lib.dc_msg_get_summary_text.assert_called_once_with(self.dc_msg, 1, 1, 40)

    def test_timestamps(self):
        lib.dc_msg_get_timestamp.return_value = 1000
        lib.dc_msg_get_received_timestamp.return_value = 0
        lib.dc_msg_get_ephemeral_timer.return_value = 0
        lib.dc_msg_get_ephemeral_timestamp.return_value = 0
        self.assertEqual(self.message.time_sent, datetime.fromtimestamp(1000, timezone.utc))
        self.assertIsNone(self.message.time_received)
        self.assertIsNone(self.message.ephemeral_timer)
        self.assertIsNone(self.message.ephemeral_timestamp)
        lib.dc_msg_get_received_timestamp.return_value = 1000
        lib.dc_msg_get_ephemeral_timer.return_value = 3600
        lib.dc_msg_get_ephemeral_timestamp.return_value = 1000
        self.assertEqual(
            self.message.time_received, datetime.fromtimestamp(1000, timezone.utc)
        )
        self.assertEqual(self.message.ephemeral_timer, 3600)
        self.assertEqual(
            self.message.ephemeral_timestamp, datetime.fromtimestamp(1000, timezone.utc)
        )

    def test_quotes(self):
        self.assertEqual(self.message.quoted_text, "text")
        lib.dc_msg_get_quoted_msg.return_value = ffi.CData()
        self.assertIsInstance(self.message.quote, Message)
        lib.dc_msg_get_quoted_msg.return_value = None
        self.assertIsNone(self.message.quote)
        self.message.quote = Message(self.account, ffi.CData())
        lib.dc_msg_set_quote.assert_called_once()

    def test_error_and_chat(self):
        self.assertEqual(self.message.error, "text")
        lib.dc_msg_get_chat_id.return_value = 3
        self.assertEqual(self.message.chat.id, 3)

    def test_override_sender_name(self):
        self.assertEqual(self.message.override_sender_name, "text")
        self.message.set_override_sender_name("Bot")
        lib.dc_msg_set_override_sender_name.assert_called_once_with(self.dc_msg, b"Bot")

    def test_sender(self):
        lib.dc_msg_get_from_id.return_value = 5
        self.assertEqual(self.message.get_sender_contact().id, 5)
        lib.dc_msg_get_from_id.return_value = const.DC_CONTACT_ID_SELF
        self.assertTrue(self.message.is_from_self())
        lib.dc_msg_get_from_id.return_value = const.DC_CONTACT_ID_DEVICE
        self.assertTrue(self.message.is_from_device())

    def test_states(self):
        lib.dc_msg_get_state.return_value = const.DC_STATE_IN_FRESH
        self.assertTrue(self.message.is_in_fresh())
        lib.dc_msg_get_state.return_value = const.DC_STATE_IN_NOTICED
        self.assertTrue(self.message.is_in_noticed())
        lib.dc_msg_get_state.return_value = const.DC_STATE_OUT_DELIVERED
        self.assertTrue(self.message.is_out_delivered())

    def test_state_of_an_unsent_message_uses_the_cached_object(self):
        unsent = Message(self.account, ffi.CData())
        lib.dc_msg_get_id.return_value = 0
        lib.dc_msg_get_state.return_value = const.DC_STATE_OUT_PENDING
        self.assertTrue(unsent.is_out_pending())

    def test_state_falls_back_when_the_message_is_gone(self):
        lib.dc_msg_get_id.return_value = 7
        lib.dc_get_msg.return_value = ffi.NULL
        lib.dc_msg_get_state.return_value = const.DC_STATE_OUT_FAILED
        self.assertTrue(self.message.is_out_failed())

    def test_seen_and_mdn_received_states(self):
        lib.dc_msg_get_id.return_value = 0
        lib.dc_msg_get_state.return_value = const.DC_STATE_IN_SEEN
        self.assertTrue(self.message.is_in_seen())
        lib.dc_msg_get_state.return_value = const.DC_STATE_OUT_MDN_RCVD
        self.assertTrue(self.message.is_out_mdn_received())

    def test_state_is_read_from_a_fresh_copy_of_a_saved_message(self):
        lib.dc_msg_get_id.return_value = 7
        lib.dc_get_msg.return_value = ffi.CData()
        lib.dc_msg_get_state.return_value = const.DC_STATE_IN_SEEN
        self.assertTrue(self.message.is_in_seen())

    def test_sender_chat_comes_from_the_sender_contact(self):
        chat = mock.Mock()
        self.message.get_sender_contact = mock.Mock(return_value=mock.Mock(get_chat=mock.Mock(return_value=chat)))
        self.assertIs(self.message.get_sender_chat(), chat)

    def test_webxdc(self):
        lib.dc_get_webxdc_status_updates.return_value = b'{"serial": 1}'
        ffi.string.return_value = b'{"serial": 1}'
        self.assertEqual(self.message.get_status_updates(5), {"serial": 1})
        lib.dc_get_webxdc_status_updates.assert_called_once_with(
            self.account._dc_context, 7, 5
        )
        lib.dc_send_webxdc_status_update.return_value = 1
        self.assertTrue(self.message.send_status_update({"a": 1}, "desc"))
        payload = lib.dc_send_webxdc_status_update.call_args[0][2]
        self.assertEqual(json.loads(payload.decode()), {"a": 1})
        self.assertTrue(self.message.send_status_update('{"b": 2}', "desc"))
        lib.dc_send_webxdc_status_update.return_value = 0
        self.assertFalse(self.message.send_status_update("{}", "desc"))

    def test_from_db(self):
        lib.dc_get_msg.return_value = ffi.CData()
        self.assertIsInstance(Message.from_db(self.account, 7), Message)
        lib.dc_get_msg.return_value = ffi.NULL
        self.assertIsNone(Message.from_db(self.account, 7))

    def test_new_empty(self):
        lib.dc_msg_new.return_value = ffi.CData()
        self.assertIsInstance(Message.new_empty(self.account, "text"), Message)
        self.assertIsInstance(Message.new_empty(self.account, 10), Message)

    def test_create_chat_accepts_the_chat(self):
        lib.dc_msg_get_chat_id.return_value = 3
        chat = self.message.create_chat()
        self.assertEqual(chat.id, 3)

    def test_repr(self):
        lib.dc_msg_get_from_id.return_value = 5
        lib.dc_msg_get_chat_id.return_value = 3
        lib.dc_contact_get_addr.return_value = b"a@b"
        lib.dc_chat_get_name.return_value = b"chat"
        lib.dc_msg_get_state.return_value = const.DC_STATE_OUT_DELIVERED
        self.assertIn("outgoing", repr(self.message))


class ViewTypeTests(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        lib.dc_msg_get_id.return_value = 7
        self.message = Message(self.account, ffi.CData())

    def check(self, const_value, method):
        lib.dc_msg_get_viewtype.return_value = const_value
        self.assertTrue(getattr(self.message, method)())
        lib.dc_msg_get_viewtype.return_value = None
        self.assertFalse(getattr(self.message, method)())

    def test_every_view_type(self):
        self.check(const.DC_MSG_TEXT, "is_text")
        self.check(const.DC_MSG_IMAGE, "is_image")
        self.check(const.DC_MSG_GIF, "is_gif")
        self.check(const.DC_MSG_STICKER, "is_sticker")
        self.check(const.DC_MSG_AUDIO, "is_audio")
        self.check(const.DC_MSG_VIDEO, "is_video")
        self.check(const.DC_MSG_WEBXDC, "is_webxdc")
        self.check(const.DC_MSG_FILE, "is_file")

    def test_view_type_needs_a_saved_message(self):
        lib.dc_msg_get_id.return_value = 0
        unsaved = Message(self.account, ffi.CData())
        with self.assertRaises(AssertionError):
            unsaved.is_text()

    def test_view_type_code_from_name(self):
        from deltachat.message import get_viewtype_code_from_name

        self.assertEqual(get_viewtype_code_from_name("text"), const.DC_MSG_TEXT)
        with self.assertRaises(ValueError):
            get_viewtype_code_from_name("nope")

    def test_mark_seen_goes_through_the_account(self):
        self.account.mark_seen_messages = mock.Mock()
        self.message.mark_seen()
        self.account.mark_seen_messages.assert_called_once_with([7])

    def test_download_state(self):
        lib.dc_msg_get_download_state.return_value = "done"
        lib.dc_get_msg.return_value = ffi.CData()
        self.assertEqual(self.message.download_state, "done")
        lib.dc_get_msg.return_value = ffi.NULL
        self.assertEqual(self.message.download_state, "done")
        self.message.download_full()
        lib.dc_download_full_msg.assert_called_once()

    def test_download_state_needs_a_saved_message(self):
        lib.dc_msg_get_id.return_value = 0
        unsaved = Message(self.account, ffi.CData())
        with self.assertRaises(AssertionError):
            unsaved.download_state


if __name__ == "__main__":
    unittest.main()
