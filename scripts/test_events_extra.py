"""Offline tests for the remaining EventFilter and HookCollection paths."""

import unittest

from deltachat_rpc_client._utils import AttrDict, _to_attrdict
from deltachat_rpc_client.const import EventType
from deltachat_rpc_client.events import (
    EventFilter,
    GroupImageChanged,
    GroupNameChanged,
    HookCollection,
    MemberListChanged,
    RawEvent,
    _tuple_of,
)


class TupleOf(unittest.TestCase):
    def test_empty_returns_empty_tuple(self):
        self.assertEqual(_tuple_of(None, EventType), ())

    def test_single_value_is_wrapped(self):
        self.assertEqual(_tuple_of(EventType.INFO, EventType), (EventType.INFO,))

    def test_iterable_is_converted(self):
        self.assertEqual(
            _tuple_of([EventType.INFO, EventType.INCOMING_MSG], EventType),
            (EventType.INFO, EventType.INCOMING_MSG),
        )

    def test_invalid_member_raises(self):
        with self.assertRaises(TypeError):
            _tuple_of(["not an event"], EventType)


class RawEventFilter(unittest.TestCase):
    def test_invalid_type_reports_it(self):
        with self.assertRaises(TypeError) as ctx:
            RawEvent(types=["nope"])
        self.assertIn("Invalid event type", str(ctx.exception))

    def test_filters_by_type(self):
        event_filter = RawEvent(types=EventType.INFO)
        self.assertTrue(event_filter.filter(AttrDict(kind=EventType.INFO)))
        self.assertFalse(event_filter.filter(AttrDict(kind=EventType.INCOMING_MSG)))

    def test_without_types_matches_everything(self):
        self.assertTrue(RawEvent().filter(AttrDict(kind=EventType.INFO)))

    def test_func_is_called(self):
        seen = []
        event_filter = RawEvent(func=lambda event: seen.append(event) or True)
        event = AttrDict(kind=EventType.INFO)
        self.assertTrue(event_filter.filter(event))
        self.assertEqual(seen, [event])

    def test_equality_and_inequality(self):
        self.assertEqual(RawEvent(types=EventType.INFO), RawEvent(types=EventType.INFO))
        self.assertNotEqual(RawEvent(types=EventType.INFO), RawEvent(types=EventType.MSGS_CHANGED))
        self.assertFalse(RawEvent() == object())
        self.assertTrue(RawEvent() != object())


class GroupFilters(unittest.TestCase):
    def test_group_name_changed(self):
        event_filter = GroupNameChanged()
        self.assertTrue(event_filter.filter(AttrDict(old_name="old")))
        self.assertEqual(event_filter, GroupNameChanged())
        self.assertFalse(event_filter == object())
        self.assertNotEqual(GroupNameChanged(), object())

    def test_member_list_changed_equality(self):
        self.assertEqual(MemberListChanged(added=True), MemberListChanged(added=True))
        self.assertNotEqual(MemberListChanged(added=True), MemberListChanged(added=False))
        self.assertNotEqual(MemberListChanged(), object())
        self.assertFalse(
            MemberListChanged(added=True).filter(AttrDict(member_added=False))
        )
        self.assertTrue(
            MemberListChanged(added=False).filter(AttrDict(member_added=False))
        )

    def test_group_image_changed_equality(self):
        self.assertEqual(GroupImageChanged(deleted=True), GroupImageChanged(deleted=True))
        self.assertNotEqual(GroupImageChanged(deleted=True), GroupImageChanged(deleted=False))
        self.assertNotEqual(GroupImageChanged(), object())
        self.assertFalse(GroupImageChanged(deleted=True).filter(AttrDict(image_deleted=False)))
        self.assertTrue(GroupImageChanged().filter(AttrDict(image_deleted=False)))


class Hooks(unittest.TestCase):
    def test_on_registers_decorated_function(self):
        hooks = HookCollection()

        @hooks.on(RawEvent)
        def handler(event):
            return event

        self.assertIsInstance(handler(RawEvent()), RawEvent)
        self.assertEqual(list(hooks), [(handler, RawEvent())])

    def test_on_accepts_filter_instance(self):
        hooks = HookCollection()
        event_filter = GroupNameChanged()

        @hooks.on(event_filter)
        def handler(event):
            return event

        self.assertIsInstance(handler(RawEvent()), RawEvent)
        self.assertIn((handler, event_filter), list(hooks))

    def test_on_rejects_invalid_filter(self):
        hooks = HookCollection()
        with self.assertRaises(AssertionError):
            hooks.on("not a filter")


class AttrDictConversion(unittest.TestCase):
    def test_to_attrdict_recurses(self):
        converted = _to_attrdict({"a": {"b": 1}, "c": [{"d": 2}]})
        self.assertIsInstance(converted, AttrDict)
        self.assertEqual(converted.a.b, 1)
        self.assertEqual(converted.c[0].d, 2)

    def test_to_attrdict_passes_other_values_through(self):
        self.assertEqual(_to_attrdict(5), 5)

    def test_missing_attribute_raises(self):
        with self.assertRaises(AttributeError):
            AttrDict().missing


if __name__ == "__main__":
    unittest.main()
