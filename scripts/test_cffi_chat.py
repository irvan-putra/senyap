"""Offline tests for the CFFI package's Chat, with a stand-in capi."""

import json
import unittest
from unittest import mock

from cffi_stub import install as _install_capi_stub

_install_capi_stub()

from deltachat import const  # noqa: E402
from deltachat.account import Account  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402
from deltachat.chat import Chat, Location  # noqa: E402
from deltachat.contact import Contact  # noqa: E402
from deltachat.message import Message  # noqa: E402


def make_account():
    account = Account.__new__(Account)
    account._dc_context = ffi.CData()
    account.create_contact = mock.Mock()
    return account


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        self.chat = Chat(self.account, 3)
        ffi.string.return_value = b"chat name"
        lib.dc_msg_get_id.return_value = 9

    def test_equality_and_repr(self):
        self.assertEqual(self.chat, Chat(self.account, 3))
        self.assertNotEqual(self.chat, Chat(self.account, 4))
        self.assertFalse(self.chat == None)  # noqa: E711
        self.assertIn("chat name", repr(self.chat))

    def test_type_queries(self):
        lib.dc_chat_get_type.return_value = const.DC_CHAT_TYPE_GROUP
        self.assertTrue(self.chat.is_group())
        self.assertTrue(self.chat.is_multiuser())
        self.assertFalse(self.chat.is_single())
        lib.dc_chat_get_type.return_value = const.DC_CHAT_TYPE_SINGLE
        self.assertTrue(self.chat.is_single())
        lib.dc_chat_get_type.return_value = const.DC_CHAT_TYPE_MAILINGLIST
        self.assertTrue(self.chat.is_mailinglist())
        lib.dc_chat_get_type.return_value = const.DC_CHAT_TYPE_BROADCAST
        self.assertTrue(self.chat.is_broadcast())
        self.assertEqual(self.chat.get_type(), const.DC_CHAT_TYPE_BROADCAST)

    def test_boolean_queries(self):
        lib.dc_chat_is_self_talk.return_value = 1
        lib.dc_chat_is_device_talk.return_value = 0
        lib.dc_chat_is_muted.return_value = 1
        lib.dc_chat_is_contact_request.return_value = 0
        lib.dc_chat_can_send.return_value = 1
        self.assertTrue(self.chat.is_self_talk())
        self.assertFalse(self.chat.is_device_talk())
        self.assertTrue(self.chat.is_muted())
        self.assertFalse(self.chat.is_contact_request())
        self.assertTrue(self.chat.can_send())

    def test_visibility_queries(self):
        lib.dc_chat_get_visibility.return_value = const.DC_CHAT_VISIBILITY_PINNED
        self.assertTrue(self.chat.is_pinned())
        self.assertFalse(self.chat.is_archived())
        lib.dc_chat_get_visibility.return_value = const.DC_CHAT_VISIBILITY_ARCHIVED
        self.assertTrue(self.chat.is_archived())

    def test_promoted(self):
        lib.dc_chat_is_unpromoted.return_value = 0
        self.assertTrue(self.chat.is_promoted())
        lib.dc_chat_is_unpromoted.return_value = 1
        self.assertFalse(self.chat.is_promoted())

    def test_name_and_color(self):
        self.assertEqual(self.chat.get_name(), "chat name")
        lib.dc_chat_get_color.return_value = 0x112233
        self.assertEqual(self.chat.get_color(), 0x112233)

    def test_set_name(self):
        lib.dc_set_chat_name.return_value = 1
        self.assertTrue(self.chat.set_name("new"))
        lib.dc_set_chat_name.assert_called_once_with(self.account._dc_context, 3, b"new")

    def test_summary(self):
        lib.dc_chat_get_info_json.return_value = ffi.CData()
        ffi.string.return_value = json.dumps({"summary_text": "hi"}).encode()
        self.assertEqual(self.chat.get_summary(), {"summary_text": "hi"})

    def test_mute_and_unmute(self):
        lib.dc_set_chat_mute_duration.return_value = 1
        self.chat.mute()
        lib.dc_set_chat_mute_duration.assert_called_with(self.account._dc_context, 3, -1)
        self.chat.mute(60)
        lib.dc_set_chat_mute_duration.assert_called_with(self.account._dc_context, 3, 60)
        self.chat.unmute()
        lib.dc_set_chat_mute_duration.assert_called_with(self.account._dc_context, 3, 0)
        lib.dc_set_chat_mute_duration.return_value = 0
        with self.assertRaises(ValueError):
            self.chat.mute()
        with self.assertRaises(ValueError):
            self.chat.unmute()

    def test_visibility_setters(self):
        lib.dc_chat_get_visibility.return_value = const.DC_CHAT_VISIBILITY_PINNED
        self.chat.pin()
        self.chat.unpin()
        lib.dc_chat_get_visibility.return_value = const.DC_CHAT_VISIBILITY_ARCHIVED
        self.chat.archive()
        self.chat.unarchive()
        calls = [call[0][2] for call in lib.dc_set_chat_visibility.call_args_list]
        self.assertEqual(
            calls,
            [
                const.DC_CHAT_VISIBILITY_PINNED,
                const.DC_CHAT_VISIBILITY_NORMAL,
                const.DC_CHAT_VISIBILITY_ARCHIVED,
                const.DC_CHAT_VISIBILITY_NORMAL,
            ],
        )

    def test_unpin_and_unarchive_do_nothing_when_not_set(self):
        lib.dc_chat_get_visibility.return_value = const.DC_CHAT_VISIBILITY_NORMAL
        lib.dc_set_chat_visibility.reset_mock()
        self.chat.unpin()
        self.chat.unarchive()
        lib.dc_set_chat_visibility.assert_not_called()

    def test_ephemeral_and_mute_duration(self):
        lib.dc_chat_get_remaining_mute_duration.return_value = 60
        lib.dc_get_chat_ephemeral_timer.return_value = 3600
        lib.dc_set_chat_ephemeral_timer.return_value = 1
        self.assertEqual(self.chat.get_mute_duration(), 60)
        self.assertEqual(self.chat.get_ephemeral_timer(), 3600)
        self.assertTrue(self.chat.set_ephemeral_timer(3600))

    def test_encryption_info_and_qr(self):
        lib.dc_get_chat_encrinfo.return_value = ffi.CData()
        lib.dc_get_securejoin_qr.return_value = ffi.CData()
        ffi.string.return_value = b"info"
        self.assertEqual(self.chat.get_encryption_info(), "info")
        self.assertEqual(self.chat.get_join_qr(), "info")

    def test_delete_block_and_accept(self):
        self.chat.delete()
        self.chat.block()
        self.chat.accept()
        lib.dc_delete_chat.assert_called_once()
        lib.dc_block_chat.assert_called_once()
        lib.dc_accept_chat.assert_called_once()

    def test_send_msg_reloads_the_sent_message(self):
        lib.dc_send_msg.return_value = 9
        lib.dc_msg_get_id.return_value = 9
        lib.dc_get_msg.return_value = ffi.CData()
        message = Message(self.account, ffi.CData())
        sent = self.chat.send_msg(message)
        self.assertIs(sent, message)

    def test_send_msg_failure(self):
        lib.dc_send_msg.return_value = 0
        message = Message(self.account, ffi.CData())
        with self.assertRaises(ValueError):
            self.chat.send_msg(message)

    def test_send_image_failure(self):
        lib.dc_send_msg.return_value = 0
        with mock.patch.object(Message, "new_empty") as new_empty:
            with self.assertRaises(ValueError):
                self.chat.send_image("/tmp/photo.png")
        new_empty.assert_called_once_with(self.account, view_type="image")

    def test_send_file_failure(self):
        lib.dc_send_msg.return_value = 0
        with mock.patch.object(Message, "new_empty") as new_empty:
            with self.assertRaises(ValueError):
                self.chat.send_file("/tmp/photo.png")
        new_empty.assert_called_once()

    def test_reload_raises_when_the_message_is_gone(self):
        lib.dc_send_msg.return_value = 9
        lib.dc_get_msg.return_value = ffi.NULL
        message = Message(self.account, ffi.CData())
        with self.assertRaises(ValueError):
            self.chat.send_msg(message)

    def test_send_msg_sync(self):
        lib.dc_send_msg_sync.return_value = 9
        lib.dc_get_msg.return_value = ffi.CData()
        message = Message(self.account, ffi.CData())
        self.assertIs(self.chat.send_msg_sync(message), message)
        lib.dc_send_msg_sync.return_value = 0
        with self.assertRaises(ValueError):
            self.chat.send_msg_sync(Message(self.account, ffi.CData()))

    def test_send_text(self):
        lib.dc_send_text_msg.return_value = 9
        lib.dc_get_msg.return_value = ffi.CData()
        self.assertIsInstance(self.chat.send_text("hi"), Message)
        lib.dc_send_text_msg.assert_called_once_with(self.account._dc_context, 3, b"hi")
        lib.dc_send_text_msg.return_value = 0
        with self.assertRaises(ValueError):
            self.chat.send_text("hi")

    def test_send_file_and_image(self):
        lib.dc_msg_new.return_value = ffi.CData()
        lib.dc_send_msg.return_value = 9
        lib.dc_get_msg.return_value = ffi.CData()
        with mock.patch("os.path.exists", return_value=True):
            self.assertIsInstance(self.chat.send_file("/tmp/f"), Message)
            self.assertIsInstance(self.chat.send_image("/tmp/i"), Message)
        lib.dc_send_msg.return_value = 0
        with mock.patch("os.path.exists", return_value=True):
            with self.assertRaises(ValueError):
                self.chat.send_file("/tmp/f")

    def test_drafts(self):
        message = Message(self.account, ffi.CData())
        self.chat.set_draft(message)
        lib.dc_set_draft.assert_called_once()
        self.chat.set_draft(None)
        lib.dc_get_draft.return_value = ffi.NULL
        self.assertIsNone(self.chat.get_draft())
        lib.dc_get_draft.return_value = ffi.CData()
        lib.dc_msg_get_id.return_value = 9
        self.assertIsInstance(self.chat.get_draft(), Message)

    def test_messages_and_fresh_count(self):
        lib.dc_array_get_cnt.return_value = 2
        lib.dc_array_get_id.side_effect = [1, 2]
        lib.dc_get_msg.return_value = ffi.CData()
        lib.dc_msg_get_id.return_value = 1
        self.assertEqual(len(self.chat.get_messages()), 2)
        lib.dc_get_fresh_msg_cnt.return_value = 4
        self.assertEqual(self.chat.count_fresh_messages(), 4)
        self.chat.mark_noticed()
        lib.dc_marknoticed_chat.assert_called_once()

    def test_add_contact(self):
        lib.dc_add_contact_to_chat.return_value = 1
        contact = Contact(self.account, 5)
        self.assertIs(self.chat.add_contact(contact), contact)
        self.account.create_contact.return_value = contact
        self.assertIs(self.chat.add_contact("a@b"), contact)
        lib.dc_add_contact_to_chat.return_value = 0
        with self.assertRaises(ValueError):
            self.chat.add_contact(contact)


class ChatTailTests(unittest.TestCase):
    def setUp(self):
        self.account = make_account()
        self.chat = Chat(self.account, 3)
        lib.reset_mock()
        lib.dc_msg_get_id.return_value = 9
        ffi.string.return_value = b"path"

    def test_remove_contact(self):
        contact = Contact(self.account, 5)
        self.account.get_contact = mock.Mock(return_value=contact)
        lib.dc_remove_contact_from_chat.return_value = 1
        self.assertIsNone(self.chat.remove_contact(5))
        lib.dc_remove_contact_from_chat.return_value = 0
        with self.assertRaises(ValueError):
            self.chat.remove_contact(5)

    def test_contacts_and_count(self):
        lib.dc_array_get_cnt.return_value = 2
        lib.dc_array_get_id.side_effect = [1, 2]
        self.assertEqual([c.id for c in self.chat.get_contacts()], [1, 2])
        lib.dc_array_get_cnt.return_value = 4
        self.assertEqual(self.chat.num_contacts(), 4)

    def test_profile_image(self):
        lib.dc_set_chat_profile_image.return_value = 1
        with mock.patch("os.path.exists", return_value=True):
            self.chat.set_profile_image("/tmp/i.png")
        lib.dc_set_chat_profile_image.return_value = 0
        with mock.patch("os.path.exists", return_value=True):
            with self.assertRaises(ValueError):
                self.chat.set_profile_image("/tmp/i.png")
        with self.assertRaises(ValueError):
            self.chat.remove_profile_image()
        lib.dc_set_chat_profile_image.return_value = 1
        self.chat.remove_profile_image()
        lib.dc_chat_get_profile_image.return_value = ffi.NULL
        self.assertIsNone(self.chat.get_profile_image())
        lib.dc_chat_get_profile_image.return_value = ffi.CData()
        self.assertEqual(self.chat.get_profile_image(), "path")

    def test_locations(self):
        import datetime

        lib.dc_is_sending_locations_to_chat.return_value = 1
        self.assertTrue(self.chat.is_sending_locations())
        self.chat.enable_sending_locations(60)
        lib.dc_send_locations_to_chat.assert_called_once()
        lib.dc_array_get_cnt.return_value = 1
        lib.dc_array_get_latitude.return_value = 1.5
        lib.dc_array_get_longitude.return_value = 2.5
        lib.dc_array_get_accuracy.return_value = 10.0
        lib.dc_array_get_timestamp.return_value = 1000
        lib.dc_array_get_marker.return_value = ffi.NULL
        locations = self.chat.get_locations(
            contact=Contact(self.account, 5),
            timestamp_from=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(len(locations), 1)
        self.assertEqual(locations[0].latitude, 1.5)
        self.assertIsNone(locations[0].marker)
        args = lib.dc_get_locations.call_args[0]
        self.assertEqual(args[2], 5)
        self.assertNotEqual(args[3], 0)
        self.assertEqual(args[4], 0)

    def test_location_equality(self):
        import datetime

        stamp = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        first = Location(1.0, 2.0, 3.0, stamp, None)
        second = Location(1.0, 2.0, 3.0, stamp, None)
        self.assertEqual(first, second)
        self.assertNotEqual(first, Location(0.0, 2.0, 3.0, stamp, None))
        with self.assertRaises(AssertionError):
            Location(1.0, 2.0, 3.0, "not a datetime", None)


if __name__ == "__main__":
    unittest.main()
