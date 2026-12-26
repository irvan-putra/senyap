#!/usr/bin/env python3
"""The client's pure helpers: event filters and the small parsers.

These need no relay and no core: they are the pieces the client decides with, and
they were the cheapest uncovered code in the package. The relay tests next door
cover the parts that need a server.

    python3 -m unittest discover -s scripts -p 'test_*.py'
"""

import unittest

from deltachat_rpc_client import events
from deltachat_rpc_client._utils import AttrDict, extract_addr, parse_system_add_remove
from deltachat_rpc_client._utils import parse_system_image_changed, parse_system_title_changed
from deltachat_rpc_client.const import EventType


def message_event(text="hello", is_bot=False, is_info=False, command=None, chat_id=1):
    return AttrDict(
        {
            "kind": EventType.INCOMING_MSG,
            "chat_id": chat_id,
            "command": command,
            "message_snapshot": AttrDict({"text": text, "is_bot": is_bot, "is_info": is_info}),
        }
    )


class RawEventFilter(unittest.TestCase):
    def test_it_matches_its_own_type(self):
        self.assertTrue(events.RawEvent(EventType.INCOMING_MSG).filter(message_event()))

    def test_it_does_not_match_another_type(self):
        self.assertFalse(events.RawEvent(EventType.INCOMING_REACTION).filter(message_event()))

    def test_several_types(self):
        raw = events.RawEvent([EventType.INCOMING_MSG, EventType.INFO])
        self.assertTrue(raw.filter(message_event()))

    def test_equality_and_hash(self):
        self.assertEqual(events.RawEvent(EventType.INFO), events.RawEvent(EventType.INFO))
        self.assertNotEqual(events.RawEvent(EventType.INFO), events.RawEvent(EventType.WARNING))
        self.assertEqual(hash(events.RawEvent(EventType.INFO)), hash(events.RawEvent(EventType.INFO)))


class NewMessageFilter(unittest.TestCase):
    def test_a_plain_message_from_a_user(self):
        self.assertTrue(events.NewMessage().filter(message_event()))

    def test_a_bot_message_is_not_matched_by_default(self):
        self.assertFalse(events.NewMessage().filter(message_event(is_bot=True)))

    def test_a_bot_message_when_bots_are_wanted(self):
        self.assertTrue(events.NewMessage(is_bot=True).filter(message_event(is_bot=True)))

    def test_info_messages(self):
        self.assertTrue(events.NewMessage(is_info=True).filter(message_event(is_info=True)))
        self.assertFalse(events.NewMessage(is_info=False).filter(message_event(is_info=True)))

    def test_a_pattern(self):
        self.assertTrue(events.NewMessage(pattern="hel").filter(message_event("hello")))
        self.assertFalse(events.NewMessage(pattern="bye").filter(message_event("hello")))

    def test_a_command(self):
        self.assertTrue(events.NewMessage(command="/help").filter(message_event(command="/help")))
        self.assertFalse(events.NewMessage(command="/help").filter(message_event(command="/other")))

    def test_a_bad_pattern_is_refused(self):
        with self.assertRaises(TypeError):
            events.NewMessage(pattern=42)

    def test_a_bad_command_is_refused(self):
        with self.assertRaises(TypeError):
            events.NewMessage(command=42)

    def test_command_and_info_together_are_refused(self):
        with self.assertRaises(AttributeError):
            events.NewMessage(command="/help", is_info=True)

    def test_equality_and_hash(self):
        self.assertEqual(events.NewMessage(pattern="a"), events.NewMessage(pattern="a"))
        self.assertNotEqual(events.NewMessage(pattern="a"), events.NewMessage(pattern="b"))
        self.assertEqual(hash(events.NewMessage(pattern="a")), hash(events.NewMessage(pattern="a")))
        self.assertNotEqual(events.NewMessage(), "not a filter")


class MemberAndGroupFilters(unittest.TestCase):
    def test_member_list_changed(self):
        added = AttrDict({"kind": EventType.CHAT_MODIFIED, "member_added": True})
        removed = AttrDict({"kind": EventType.CHAT_MODIFIED, "member_added": False})
        self.assertTrue(events.MemberListChanged(added=True).filter(added))
        self.assertFalse(events.MemberListChanged(added=True).filter(removed))
        self.assertTrue(events.MemberListChanged().filter(removed))
        self.assertEqual(events.MemberListChanged(added=True), events.MemberListChanged(added=True))

    def test_group_image_changed(self):
        deleted = AttrDict({"kind": EventType.CHAT_MODIFIED, "image_deleted": True})
        replaced = AttrDict({"kind": EventType.CHAT_MODIFIED, "image_deleted": False})
        self.assertTrue(events.GroupImageChanged(deleted=True).filter(deleted))
        self.assertFalse(events.GroupImageChanged(deleted=True).filter(replaced))
        self.assertEqual(events.GroupImageChanged(deleted=True), events.GroupImageChanged(deleted=True))

    def test_group_name_changed(self):
        self.assertTrue(events.GroupNameChanged().filter(AttrDict({"kind": EventType.CHAT_MODIFIED})))
        self.assertEqual(events.GroupNameChanged(), events.GroupNameChanged())


class Parsers(unittest.TestCase):
    def test_extract_addr(self):
        self.assertEqual(extract_addr("Somebody (alice@example.org)"), "alice@example.org")
        self.assertEqual(extract_addr("bob@example.org."), "bob@example.org")

    def test_image_changed(self):
        self.assertEqual(
            parse_system_image_changed("Group image changed by Alice."),
            ("alice", False),
        )
        self.assertEqual(
            parse_system_image_changed("Group image deleted by Alice."),
            ("alice", True),
        )
        self.assertIsNone(parse_system_image_changed("nothing to parse"))

    def test_title_changed(self):
        self.assertEqual(
            parse_system_title_changed('Group name changed from "a" to "b" by Alice.'),
            ("alice", "a"),
        )
        self.assertIsNone(parse_system_title_changed("nothing to parse"))

    def test_add_remove(self):
        self.assertEqual(
            parse_system_add_remove("Member Alice added by Bob."),
            ("added", "alice", "bob"),
        )
        self.assertEqual(
            parse_system_add_remove("You removed member Alice."),
            ("removed", "alice", "me"),
        )
        self.assertEqual(
            parse_system_add_remove("Group left by Alice."),
            ("removed", "alice", "alice"),
        )
        self.assertIsNone(parse_system_add_remove("nothing to parse"))

    def test_a_group_left_notice_without_an_address_is_not_a_removal(self):
        self.assertIsNone(parse_system_add_remove("group left by "))


class AttrDictAccess(unittest.TestCase):
    def test_attribute_access_and_setting(self):
        value = AttrDict({"a": 1})
        self.assertEqual(value.a, 1)
        value.b = 2
        self.assertEqual(value.b, 2)
        with self.assertRaises(AttributeError):
            value.missing

    def test_setting_a_key_that_exists_is_refused(self):
        value = AttrDict({"a": 1})
        with self.assertRaises(AttributeError):
            value.a = 2
