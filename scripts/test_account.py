"""Offline tests for the Account wrapper, using a fake RPC client."""

import unittest
from pathlib import Path

from deltachat_rpc_client._utils import AttrDict
from deltachat_rpc_client.account import Account
from deltachat_rpc_client.chat import Chat
from deltachat_rpc_client.const import (
    ChatlistFlag,
    ContactFlag,
    EventType,
    SpecialContactId,
)
from deltachat_rpc_client.contact import Contact
from deltachat_rpc_client.message import Message


class FakeCall:
    def __init__(self, rpc, name):
        self.rpc = rpc
        self.name = name

    def __call__(self, *args, **kwargs):
        self.rpc.calls.append((self.name, args, kwargs))
        return self.rpc.results.get(self.name)

    def future(self, *args, **kwargs):
        self.rpc.calls.append((self.name + ".future", args, kwargs))
        return lambda: self.rpc.results.get(self.name)


class FakeRpc:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}
        self._calls = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._calls:
            self._calls[name] = FakeCall(self, name)
        return self._calls[name]


class FakeManager:
    def __init__(self, rpc=None):
        self.rpc = rpc or FakeRpc()
        self.added = 0

    def add_account(self):
        self.added += 1
        return Account(self, 100 + self.added)


class FakeRpcPrivateNames(unittest.TestCase):
    def test_a_private_name_is_not_a_call(self):
        rpc = FakeRpc()
        with self.assertRaises(AttributeError):
            rpc._not_a_method


def make_account(results=None):
    manager = FakeManager(FakeRpc(results))
    return Account(manager, 1), manager


class AccountConfig(unittest.TestCase):
    def test_config_calls(self):
        ac, manager = make_account()
        rpc = manager.rpc
        ac.set_config("displayname", "Alice")
        ac.get_config("displayname")
        ac.update_config(a="1", b="2")
        ac.set_avatar("/tmp/a.png")
        ac.set_avatar(None)
        ac.get_avatar()
        self.assertEqual(
            [c[0] for c in rpc.calls],
            [
                "set_config",
                "get_config",
                "set_config",
                "set_config",
                "set_config",
                "set_config",
                "get_config",
            ],
        )
        self.assertEqual(rpc.calls[4][1], (1, "selfavatar", "/tmp/a.png"))
        self.assertEqual(rpc.calls[5][1], (1, "selfavatar", None))

    def test_info_size_and_flags(self):
        ac, manager = make_account({"get_info": {"addr": "a@b"}, "is_configured": True})
        self.assertEqual(ac.get_info().addr, "a@b")
        ac.get_size()
        self.assertTrue(ac.is_configured())
        self.assertEqual(
            [c[0] for c in manager.rpc.calls],
            ["get_info", "get_account_file_size", "is_configured"],
        )

    def test_io_and_events(self):
        ac, manager = make_account(
            {"wait_for_event": {"kind": "Info"}, "clear_all_events": None}
        )
        ac.start_io()
        ac.stop_io()
        self.assertEqual(ac.wait_for_event().kind, "Info")
        ac.clear_all_events()
        ac.remove()
        self.assertEqual(
            [c[0] for c in manager.rpc.calls],
            ["start_io", "stop_io", "wait_for_event", "clear_all_events", "remove_account"],
        )

    def test_wait_for_event_filters_by_type(self):
        events = [{"kind": "Info"}, {"kind": "IncomingMsg"}]
        ac, manager = make_account()
        manager.rpc.wait_for_event = FakeCall(manager.rpc, "wait_for_event")
        manager.rpc.results["wait_for_event"] = None

        def popping(account_id):
            manager.rpc.calls.append(("wait_for_event", (account_id,), {}))
            return events.pop(0)

        manager.rpc.wait_for_event = popping
        event = ac.wait_for_event(EventType.INCOMING_MSG)
        self.assertEqual(event.kind, "IncomingMsg")
        self.assertEqual(len(manager.rpc.calls), 2)

    def test_wait_for_realtime_data(self):
        ac, manager = make_account()
        events = [
            {"kind": EventType.WEBXDC_REALTIME_DATA, "msg_id": 1, "data": b"x"},
            {"kind": EventType.WEBXDC_REALTIME_DATA, "msg_id": 2, "data": b"hello"},
        ]
        manager.rpc.wait_for_event = lambda account_id: events.pop(0)
        self.assertEqual(ac.wait_for_realtime_data(2), b"hello")

    def test_qr_and_transport_calls(self):
        ac, manager = make_account({"list_transports": [{"addr": "a@b"}]})
        ac.check_qr("dcaccount:example.org")
        ac.set_config_from_qr("dcaccount:example.org")
        ac.configure()
        ac.add_or_update_transport({"addr": "a@b", "password": "x"})
        ac.add_transport_from_qr("dcaccount:example.org")
        ac.add_pseudo_transport("a@b")
        ac.init_transports()
        ac.delete_transport("a@b")
        self.assertEqual(ac.list_transports(), [{"addr": "a@b"}])
        names = [c[0] for c in manager.rpc.calls]
        self.assertEqual(
            names,
            [
                "check_qr",
                "set_config_from_qr",
                "configure.future",
                "add_or_update_transport.future",
                "add_transport_from_qr.future",
                "add_pseudo_transport.future",
                "init_transports.future",
                "delete_transport",
                "list_transports.future",
            ],
        )

    def test_bring_online(self):
        ac, manager = make_account()
        ac.bring_online()
        self.assertEqual(
            [c[0] for c in manager.rpc.calls],
            ["start_io", "wait_for_all_work_done", "clear_all_events"],
        )


class AccountObjects(unittest.TestCase):
    def test_contact_and_chat_factories(self):
        ac, manager = make_account(
            {
                "create_contact": 5,
                "create_group_chat": 7,
                "create_broadcast": 8,
                "secure_join": 9,
                "get_chat_securejoin_qr_code": "qr",
                "get_chat_securejoin_qr_code_svg": ("qr", "<svg/>"),
                "get_contact": {"address": "a@b"},
            }
        )
        contact = ac.create_contact("a@b")
        self.assertEqual((contact.account, contact.id), (ac, 5))
        # int and Contact arguments are resolved to their address, then created.
        self.assertEqual(ac.create_contact(6).id, 5)
        self.assertEqual(ac.create_contact(contact).id, 5)
        self.assertEqual(ac.get_contact_by_id(4).id, 4)
        self.assertEqual(ac.get_chat_by_id(3).id, 3)
        self.assertEqual(ac.create_group("g").id, 7)
        self.assertEqual(ac.create_broadcast("c").id, 8)
        self.assertEqual(ac.secure_join("qr").id, 9)
        self.assertEqual(ac.get_qr_code(), "qr")
        self.assertEqual(ac.get_qr_code_svg(), ("qr", "<svg/>"))
        self.assertEqual(ac.self_contact.id, SpecialContactId.SELF)
        self.assertEqual(ac.device_contact.id, SpecialContactId.DEVICE)
        self.assertIsInstance(ac.get_message_by_id(3), Message)

    def test_create_contact_from_account_uses_vcard(self):
        ac, manager = make_account({"import_vcard_contents": [11]})
        other = Account(manager, 2)
        manager.rpc.results["make_vcard"] = "BEGIN:VCARD"
        manager.rpc.results["get_contact"] = {"address": "b@c"}
        contact = ac.create_contact(other)
        self.assertEqual(contact.id, 11)
        self.assertIn("make_vcard", [c[0] for c in manager.rpc.calls])
        self.assertIn("import_vcard_contents", [c[0] for c in manager.rpc.calls])

    def test_make_vcard_and_import(self):
        ac, manager = make_account({"make_vcard": "vcard", "import_vcard_contents": [1, 2]})
        contacts = [Contact(ac, 1), Contact(ac, 2)]
        self.assertEqual(ac.make_vcard(contacts), "vcard")
        self.assertEqual(manager.rpc.calls[0][1], (1, [1, 2]))
        imported = ac.import_vcard("vcard")
        self.assertEqual([c.id for c in imported], [1, 2])

    def test_make_vcard_rejects_foreign_contacts(self):
        ac, manager = make_account()
        other = Account(manager, 2)
        with self.assertRaises(AssertionError):
            ac.make_vcard([Contact(other, 1)])

    def test_contact_lookup_by_addr(self):
        ac, manager = make_account({"lookup_contact_id_by_addr": 4})
        self.assertEqual(ac.get_contact_by_addr("a@b").id, 4)
        manager.rpc.results["lookup_contact_id_by_addr"] = 0
        self.assertFalse(ac.get_contact_by_addr("nobody@b"))

    def test_blocked_and_regular_contacts(self):
        ac, manager = make_account(
            {
                "get_blocked_contacts": [{"id": 1, "address": "a@b"}],
                "get_contacts": [{"id": 1, "address": "a@b"}],
                "get_contact_ids": [1, 2],
            }
        )
        blocked = ac.get_blocked_contacts()
        self.assertEqual(blocked[0].contact.id, 1)
        snapshots = ac.get_contacts(snapshot=True)
        self.assertEqual(snapshots[0].contact.id, 1)
        contacts = ac.get_contacts("q", with_self=True)
        self.assertEqual([c.id for c in contacts], [1, 2])
        self.assertEqual(manager.rpc.calls[-1][1][1], ContactFlag.ADD_SELF)

    def test_get_chat_by_contact(self):
        ac, manager = make_account({"get_chat_id_by_contact_id": 7})
        self.assertEqual(ac.get_chat_by_contact(3).id, 7)
        manager.rpc.results["get_chat_id_by_contact_id"] = 0
        self.assertIsNone(ac.get_chat_by_contact(Contact(ac, 3)))
        with self.assertRaises(ValueError):
            ac.get_chat_by_contact("nope")

    def test_get_chatlist_entries_and_snapshots(self):
        ac, manager = make_account(
            {
                "get_chatlist_entries": [1, 2],
                "get_chatlist_items_by_entries": {
                    "1": {"id": 1, "name": "a"},
                    "2": {"id": 2, "name": "b"},
                },
            }
        )
        chats = ac.get_chatlist(archived_only=True, for_forwarding=True, no_specials=True)
        self.assertEqual([c.id for c in chats], [1, 2])
        flags = manager.rpc.calls[0][1][1]
        self.assertEqual(
            flags,
            ChatlistFlag.ARCHIVED_ONLY | ChatlistFlag.FOR_FORWARDING | ChatlistFlag.NO_SPECIALS,
        )
        items = ac.get_chatlist(alldone_hint=True, snapshot=True)
        self.assertEqual([item.chat.id for item in items], [1, 2])

    def test_messages_and_backup(self):
        ac, manager = make_account(
            {
                "get_fresh_msgs": [1],
                "get_next_msgs": [2],
                "wait_next_msgs": [3],
            }
        )
        msgs = [Message(ac, 9), Message(ac, 10)]
        ac.mark_seen_messages(msgs)
        ac.delete_messages(msgs)
        self.assertEqual([m.id for m in ac.get_fresh_messages()], [1])
        self.assertEqual([m.id for m in ac.get_next_messages()], [2])
        self.assertEqual([m.id for m in ac.wait_next_messages()], [3])
        ac.export_backup(Path("/tmp/backup.tar"), "pw")
        ac.import_backup(Path("/tmp/backup.tar"), "pw")
        self.assertEqual(manager.rpc.calls[0][1], (1, [9, 10]))
        self.assertEqual(manager.rpc.calls[1][1], (1, [9, 10]))
        self.assertEqual(manager.rpc.calls[-1][1], (1, "/tmp/backup.tar", "pw"))

    def test_wait_helpers(self):
        ac, manager = make_account()
        events = [
            {"kind": EventType.INCOMING_MSG, "msg_id": 4},
            {"kind": EventType.MSGS_CHANGED, "msg_id": 5},
            {"kind": EventType.MSGS_NOTICED, "msg_id": 6},
            {"kind": EventType.REACTIONS_CHANGED, "msg_id": 7},
            {"kind": "SecurejoinInviterProgress", "progress": 1000},
            {"kind": "SecurejoinJoinerProgress", "progress": 1000},
        ]
        manager.rpc.wait_for_event = lambda account_id: events.pop(0)
        self.assertEqual(ac.wait_for_incoming_msg().id, 4)
        self.assertEqual(ac.wait_for_msgs_changed_event().kind, EventType.MSGS_CHANGED)
        self.assertEqual(ac.wait_for_msgs_noticed_event().kind, EventType.MSGS_NOTICED)
        self.assertEqual(ac.wait_for_reactions_changed().kind, EventType.REACTIONS_CHANGED)
        self.assertIsNone(ac.wait_for_securejoin_inviter_success())
        self.assertIsNone(ac.wait_for_securejoin_joiner_success())

    def test_clone(self):
        ac, manager = make_account({"get_backup_qr": "qr"})
        cloned = ac.clone()
        self.assertEqual(cloned.id, 101)
        self.assertEqual(manager.added, 1)
        self.assertEqual(
            [c[0] for c in manager.rpc.calls],
            ["provide_backup.future", "get_backup_qr", "get_backup"],
        )

    def test_create_chat_and_device_chat(self):
        ac, manager = make_account(
            {
                "create_contact": 5,
                "get_chat_id_by_contact_id": 8,
                "import_vcard_contents": [5],
                "make_vcard": "BEGIN:VCARD",
                "get_contact": {"address": "b@c"},
            }
        )
        chat = ac.create_chat(Account(manager, 2))
        self.assertIsInstance(chat, Chat)


    def test_device_chat_is_the_device_contacts_chat(self):
        ac, manager = make_account({"create_chat_by_contact_id": 12})
        chat = ac.get_device_chat()
        self.assertIsInstance(chat, Chat)
        self.assertEqual(chat.id, 12)

    def test_waiting_helpers_ask_for_their_own_event_type(self):
        ac, manager = make_account()
        asked = []
        ac.wait_for_event = lambda kind=None: asked.append(kind) or "event"
        self.assertEqual(ac.wait_for_incoming_msg_event(), "event")
        self.assertEqual(asked, [EventType.INCOMING_MSG])

    def test_securejoin_waits_skip_progress_that_is_not_the_end(self):
        ac, manager = make_account()
        events = [
            AttrDict(kind="SecurejoinInviterProgress", progress=10),
            AttrDict(kind="SecurejoinInviterProgress", progress=1000),
            AttrDict(kind="SecurejoinJoinerProgress", progress=10),
            AttrDict(kind="SecurejoinJoinerProgress", progress=1000),
        ]
        ac.wait_for_event = lambda kind=None: events.pop(0)
        ac.wait_for_securejoin_inviter_success()
        ac.wait_for_securejoin_joiner_success()
        self.assertEqual(events, [])

    def test_self_keys_ice_servers_and_location_state(self):
        ac, manager = make_account(
            {"ice_servers": '["stun:example.org"]', "is_sending_locations": True}
        )
        ac.export_self_keys("/tmp/keys")
        ac.import_self_keys("/tmp/keys")
        self.assertEqual(ac.ice_servers(), ["stun:example.org"])
        self.assertTrue(ac.is_sending_locations())
        self.assertEqual(
            [call[0] for call in manager.rpc.calls],
            ["export_self_keys", "import_self_keys", "ice_servers", "is_sending_locations"],
        )
        self.assertEqual(manager.rpc.calls[0][1], (1, "/tmp/keys", ""))

    def test_create_contact_from_an_account_can_name_the_contact(self):
        ac, manager = make_account({"import_vcard_contents": [11], "make_vcard": "BEGIN:VCARD"})
        contact = ac.create_contact(Account(manager, 2), name="Bob")
        self.assertEqual(contact.id, 11)
        self.assertIn(("change_contact_name", (1, 11, "Bob"), {}), manager.rpc.calls)


if __name__ == "__main__":
    unittest.main()
