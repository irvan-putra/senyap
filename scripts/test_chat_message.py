"""Offline tests for Chat, Message, Contact and the DeltaChat manager."""

import datetime
import unittest

from deltachat_rpc_client._utils import AttrDict
from deltachat_rpc_client.account import Account
from deltachat_rpc_client.chat import Chat
from deltachat_rpc_client.const import ChatVisibility, EventType, ViewType
from deltachat_rpc_client.contact import Contact
from deltachat_rpc_client.deltachat import DeltaChat
from deltachat_rpc_client.message import Message

from test_account import FakeRpc, make_account


class ChatBasics(unittest.TestCase):
    def setUp(self):
        self.account, self.manager = make_account()
        self.rpc = self.manager.rpc
        self.chat = Chat(self.account, 7)

    def names(self):
        return [c[0] for c in self.rpc.calls]

    def test_lifecycle_calls(self):
        self.chat.delete()
        self.chat.block()
        self.chat.accept()
        self.chat.leave()
        self.assertEqual(self.names(), ["delete_chat", "block_chat", "accept_chat", "leave_group"])
        self.assertEqual(self.rpc.calls[0][1], (1, 7))

    def test_mute_variants(self):
        self.chat.mute()
        self.chat.mute(60)
        self.chat.unmute()
        durations = [c[1][2] for c in self.rpc.calls]
        self.assertEqual(
            durations,
            [{"kind": "Forever"}, {"kind": "Until", "duration": 60}, {"kind": "NotMuted"}],
        )
        with self.assertRaises(AssertionError):
            self.chat.mute(0)

    def test_visibility_calls(self):
        self.chat.pin()
        self.chat.unpin()
        self.chat.archive()
        self.chat.unarchive()
        self.assertEqual(
            [c[1][2] for c in self.rpc.calls],
            [
                ChatVisibility.PINNED,
                ChatVisibility.NORMAL,
                ChatVisibility.ARCHIVED,
                ChatVisibility.NORMAL,
            ],
        )

    def test_name_timer_and_info(self):
        self.rpc.results["get_chat_encryption_info"] = "info"
        self.rpc.results["get_chat_securejoin_qr_code"] = "qr"
        self.rpc.results["get_chat_securejoin_qr_code_svg"] = ("qr", "<svg/>")
        self.chat.set_name("group")
        self.chat.set_ephemeral_timer(3600)
        self.assertEqual(self.chat.get_encryption_info(), "info")
        self.assertEqual(self.chat.get_qr_code(), "qr")
        self.assertEqual(self.chat.get_qr_code_svg(), ("qr", "<svg/>"))

    def test_snapshots_and_can_send(self):
        self.rpc.results["get_basic_chat_info"] = {"name": "basic"}
        self.rpc.results["get_full_chat_by_id"] = {"name": "full"}
        self.rpc.results["can_send"] = True
        self.assertEqual(self.chat.get_basic_snapshot().chat, self.chat)
        self.assertEqual(self.chat.get_basic_snapshot().name, "basic")
        self.assertEqual(self.chat.get_full_snapshot().name, "full")
        self.assertTrue(self.chat.can_send())

    def test_send_message_draft(self):
        self.rpc.results["send_msg"] = 42
        msg = self.chat.send_message(
            text="hi",
            html="<b>hi</b>",
            viewtype=ViewType.TEXT,
            file="/tmp/f",
            filename="f",
            location=(1.0, 2.0),
            override_sender_name="Bot",
            quoted_msg=Message(self.account, 5),
        )
        self.assertEqual(msg.id, 42)
        draft = self.rpc.calls[0][1][2]
        self.assertEqual(draft["quotedMessageId"], 5)
        self.assertEqual(draft["overrideSenderName"], "Bot")
        self.assertEqual(draft["location"], (1.0, 2.0))

    def test_send_helpers(self):
        self.rpc.results.update(
            {
                "send_msg": 1,
                "misc_send_text_message": 2,
                "send_videochat_invitation": 3,
                "send_sticker": 4,
                "place_outgoing_call": 5,
            }
        )
        self.assertEqual(self.chat.send_text("hi").id, 2)
        self.assertEqual(self.chat.send_file("/tmp/f").id, 1)
        self.assertEqual(self.chat.send_videochat_invitation().id, 3)
        self.assertEqual(self.chat.send_sticker("/tmp/s").id, 4)
        self.assertEqual(self.chat.place_outgoing_call("info", True).id, 5)

    def test_resend_and_forward(self):
        msgs = [Message(self.account, 1), Message(self.account, 2)]
        self.chat.resend_messages(msgs)
        self.chat.forward_messages(msgs)
        self.assertEqual(self.rpc.calls[0][1], (1, [1, 2]))
        self.assertEqual(self.rpc.calls[1][1], (1, [1, 2], 7))

    def test_a_draft_quoting_a_message_sends_its_id(self):
        quoted = Message(self.account, 9)
        self.chat.set_draft(text="t", quoted_msg=quoted)
        self.assertEqual(self.rpc.calls[0][1][5], 9)

    def test_draft_helpers(self):
        self.chat.set_draft(text="t", file="/tmp/f", filename="f", quoted_msg=3, viewtype="Text")
        self.chat.remove_draft()
        self.assertEqual(
            self.rpc.calls[0][1], (1, 7, "t", "/tmp/f", "f", 3, "Text")
        )
        self.rpc.results["get_draft"] = None
        self.assertIsNone(self.chat.get_draft())
        self.rpc.results["get_draft"] = {
            "chat_id": 7,
            "from_id": 2,
            "id": 9,
            "text": "draft",
        }
        draft = self.chat.get_draft()
        self.assertEqual(draft.chat.id, 7)
        self.assertEqual(draft.sender.id, 2)
        self.assertEqual(draft.message.id, 9)

    def test_messages_and_counts(self):
        self.rpc.results.update(
            {
                "get_message_ids": [1, 2],
                "get_fresh_msg_cnt": 3,
            }
        )
        self.assertEqual([m.id for m in self.chat.get_messages(add_daymarker=True)], [1, 2])
        self.assertEqual(self.rpc.calls[0][1], (1, 7, False, True))
        self.assertEqual(self.chat.get_fresh_message_count(), 3)
        self.chat.mark_noticed()
        self.chat.mark_fresh()
        self.assertEqual(self.names()[-2:], ["marknoticed_chat", "markfresh_chat"])

    def test_add_and_remove_contacts(self):
        self.rpc.results["create_contact"] = 11
        self.rpc.results["get_contact"] = {"address": "a@b"}
        self.rpc.results["make_vcard"] = "BEGIN:VCARD"
        self.rpc.results["import_vcard_contents"] = [11]
        self.chat.add_contact(3, "a@b", Contact(self.account, 4), Account(self.manager, 2))
        self.chat.remove_contact(3, "a@b", Contact(self.account, 4), Account(self.manager, 2))
        added = [c[1][2] for c in self.rpc.calls if c[0] == "add_contact_to_chat"]
        removed = [c[1][2] for c in self.rpc.calls if c[0] == "remove_contact_from_chat"]
        self.assertEqual(added, [3, 11, 4, 11])
        self.assertEqual(removed, [3, 11, 4, 11])

    def test_contact_lists(self):
        self.rpc.results["get_chat_contacts"] = [1, 2]
        self.rpc.results["get_past_chat_contacts"] = [3]
        self.assertEqual([c.id for c in self.chat.get_contacts()], [1, 2])
        self.assertEqual(self.chat.num_contacts(), 2)
        self.assertEqual([c.id for c in self.chat.get_past_contacts()], [3])

    def test_images_and_locations(self):
        self.rpc.results["is_sending_locations_to_chat"] = True
        self.rpc.results["get_locations"] = [
            {"contact_id": 2, "msg_id": 5},
            {"contact_id": 2, "msg_id": 6},
        ]
        self.chat.set_image("/tmp/i")
        self.chat.remove_image()
        self.chat.send_locations(60)
        self.assertTrue(self.chat.is_sending_locations())
        self.assertEqual(self.rpc.calls[1][1], (1, 7, None))
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        end = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)
        locations = self.chat.get_locations(Contact(self.account, 2), start, end)
        self.assertEqual(len(locations), 2)
        self.assertEqual(locations[0].chat, self.chat)
        self.assertEqual(locations[0].contact.id, 2)
        self.assertEqual(locations[0].message.id, 5)
        self.assertIs(locations[0].contact, locations[1].contact)

    def test_get_locations_defaults(self):
        self.rpc.results["get_locations"] = []
        self.assertEqual(self.chat.get_locations(), [])
        self.assertEqual(self.rpc.calls[0][1], (1, 7, 0, 0, 0))

    def test_send_contact(self):
        self.rpc.results["make_vcard"] = "BEGIN:VCARD"
        self.chat.send_contact(Contact(self.account, 4))
        self.assertEqual(self.rpc.calls[0][0], "make_vcard")
        draft = self.rpc.calls[-1][1][2]
        self.assertEqual(draft["viewtype"], ViewType.VCARD)
        self.assertTrue(draft["file"].endswith(".vcard"))


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.account, self.manager = make_account()
        self.rpc = self.manager.rpc
        self.message = Message(self.account, 9)

    def test_reactions_and_snapshot(self):
        self.rpc.results.update(
            {
                "send_reaction": 10,
                "get_message": {"chat_id": 7, "from_id": 2},
                "get_message_reactions": None,
                "get_message_read_receipts": [{"contact_id": 2}],
                "get_message_read_receipt_count": 1,
            }
        )
        self.assertEqual(self.message.send_reaction("👍").id, 10)
        self.assertEqual(self.rpc.calls[0][1], (1, 9, ("👍",)))
        snapshot = self.message.get_snapshot()
        self.assertEqual(snapshot.chat.id, 7)
        self.assertEqual(snapshot.sender.id, 2)
        self.assertIs(snapshot.message, self.message)
        self.assertIsNone(self.message.get_reactions())
        self.rpc.results["get_message_reactions"] = {"reactions": []}
        self.assertEqual(self.message.get_reactions().reactions, [])
        self.assertEqual(self.message.get_read_receipts()[0].contact_id, 2)
        self.assertEqual(self.message.get_read_receipt_count(), 1)

    def test_sender_mark_seen_exists(self):
        self.rpc.results.update(
            {
                "get_message": {"chat_id": 7, "from_id": 2},
                "get_existing_msg_ids": [9],
            }
        )
        self.assertEqual(self.message.get_sender_contact().id, 2)
        self.message.mark_seen()
        self.assertTrue(self.message.exists())
        self.rpc.results["get_existing_msg_ids"] = []
        self.assertFalse(self.message.exists())

    def test_webxdc(self):
        self.rpc.results.update(
            {
                "get_webxdc_status_updates": '{"serial": 1}',
                "get_webxdc_info": {"name": "app"},
                "get_message_info": "info",
            }
        )
        self.message.send_webxdc_status_update({"a": 1}, "desc")
        self.message.send_webxdc_status_update('{"a": 2}', "desc")
        self.assertEqual(self.rpc.calls[0][1][2], '{"a": 1}')
        self.assertEqual(self.rpc.calls[1][1][2], '{"a": 2}')
        self.assertEqual(self.message.get_webxdc_status_updates(), {"serial": 1})
        self.assertEqual(self.message.get_webxdc_info(), {"name": "app"})
        self.assertEqual(self.message.get_info(), "info")

    def test_wait_until_delivered(self):
        events = [
            AttrDict(kind=EventType.INFO),
            AttrDict(kind=EventType.MSG_DELIVERED, msg_id=9),
        ]
        self.account.wait_for_event = lambda *a: events.pop(0)
        self.assertIsNone(self.message.wait_until_delivered())

    def test_resend_and_realtime(self):
        self.message.resend()
        self.message.send_webxdc_realtime_advertisement()
        self.message.send_webxdc_realtime_data(b"abc")
        self.assertEqual(self.rpc.calls[0][1], (1, [9]))
        self.assertEqual(
            [c[0] for c in self.rpc.calls],
            [
                "resend_messages",
                "send_webxdc_realtime_advertisement.future",
                "send_webxdc_realtime_data.future",
            ],
        )
        self.assertEqual(self.rpc.calls[2][1], (1, 9, [97, 98, 99]))

    def test_calls(self):
        self.rpc.results["call_info"] = {"state": "ringing"}
        self.message.accept_incoming_call("info")
        self.message.end_call()
        self.assertEqual(self.message.get_call_info().state, "ringing")
        self.assertEqual(
            [c[0] for c in self.rpc.calls],
            ["accept_incoming_call", "end_call", "call_info"],
        )


class ContactTests(unittest.TestCase):
    def setUp(self):
        self.account, self.manager = make_account()
        self.rpc = self.manager.rpc
        self.contact = Contact(self.account, 4)

    def test_simple_calls(self):
        self.rpc.results.update(
            {
                "get_contact_encryption_info": "info",
                "get_contact": {"address": "a@b"},
                "create_chat_by_contact_id": 7,
                "make_vcard": "vcard",
            }
        )
        self.contact.block()
        self.contact.unblock()
        self.contact.delete()
        self.contact.set_name("Alice")
        self.assertEqual(self.contact.get_encryption_info(), "info")
        self.assertEqual(self.contact.get_snapshot().contact, self.contact)
        self.assertEqual(self.contact.get_snapshot().address, "a@b")
        self.assertEqual(self.contact.create_chat().id, 7)
        self.assertEqual(self.contact.make_vcard(), "vcard")
        self.assertEqual(
            [c[0] for c in self.rpc.calls][:4],
            ["block_contact", "unblock_contact", "delete_contact", "change_contact_name"],
        )


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.rpc = FakeRpc(
            {
                "add_account": 5,
                "get_all_account_ids": [1, 2],
                "get_system_info": {"version": "2.69.0"},
                "set_location": True,
                "is_sending_finished": True,
                "wait_for_event": {"kind": "Info"},
            }
        )
        self.dc = DeltaChat(self.rpc)

    def test_account_management(self):
        self.assertEqual(self.dc.add_account().id, 5)
        self.assertEqual([a.id for a in self.dc.get_all_accounts()], [1, 2])
        self.dc.start_io()
        self.dc.stop_io()
        self.dc.background_fetch(5)
        self.dc.stop_background_fetch()
        self.dc.maybe_network()
        self.assertEqual(
            [c[0] for c in self.rpc.calls],
            [
                "add_account",
                "get_all_account_ids",
                "start_io_for_all_accounts",
                "stop_io_for_all_accounts",
                "background_fetch.future",
                "stop_background_fetch",
                "maybe_network",
            ],
        )

    def test_system_and_location(self):
        self.assertEqual(self.dc.get_system_info().version, "2.69.0")
        self.dc.set_translations({"a": "b"})
        self.assertTrue(self.dc.set_location(1.0, 2.0, 10))
        self.dc.stop_sending_locations()
        self.assertTrue(self.dc.is_sending_finished())
        self.assertEqual(self.rpc.calls[1][1], ({"a": "b"},))

    def test_wait_for_event_filters(self):
        events = [
            AttrDict(kind="Info"),
            AttrDict(kind=EventType.INCOMING_MSG),
            AttrDict(kind="Info2"),
        ]
        self.rpc.wait_for_event = lambda account_id: events.pop(0)
        event = self.dc.wait_for_event(EventType.INCOMING_MSG)
        self.assertEqual(event.kind, EventType.INCOMING_MSG)
        self.assertEqual(self.dc.wait_for_event().kind, "Info2")


if __name__ == "__main__":
    unittest.main()
