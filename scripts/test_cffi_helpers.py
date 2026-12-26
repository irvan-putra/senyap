"""Offline tests for the CFFI package's pure-Python helpers.

The bindings link against libdeltachat, so the package cannot be imported
without a build of the Rust library. These tests put a stand-in `deltachat.capi`
in place first: the helpers below do their own work in Python (argument
conversion, error checks, caching), and that work is what they exercise.
"""

import sys
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

if "deltachat.capi" not in sys.modules:
    _capi = types.ModuleType("deltachat.capi")
    _capi.ffi = mock.MagicMock()
    _capi.lib = mock.MagicMock()
    sys.modules["deltachat.capi"] = _capi

from deltachat import cutil, props  # noqa: E402
from deltachat.capi import ffi, lib  # noqa: E402


class CachedProperty(unittest.TestCase):
    def test_computes_once_and_caches(self):
        calls = []

        class Thing:
            @props.cached
            def value(self):
                calls.append(1)
                return len(calls)

        thing = Thing()
        self.assertEqual(thing.value, 1)
        self.assertEqual(thing.value, 1)
        self.assertEqual(len(calls), 1)

    def test_set_and_delete(self):
        class Thing:
            @props.cached
            def value(self):
                return "computed"

        thing = Thing()
        thing.value = "set"
        self.assertEqual(thing.value, "set")
        del thing.value
        self.assertEqual(thing.value, "computed")

    def test_with_doc_keeps_the_docstring(self):
        class Thing:
            @props.with_doc
            def value(self):
                """the docs"""
                return 1

        self.assertEqual(Thing.value.__doc__, "the docs")


class CharPointers(unittest.TestCase):
    def setUp(self):
        ffi.NULL = object()
        self.ffi = ffi
        self.lib = lib

    def test_as_dc_charpointer_keeps_bytes(self):
        self.assertEqual(cutil.as_dc_charpointer(b"abc"), b"abc")

    def test_as_dc_charpointer_encodes_text(self):
        self.assertEqual(cutil.as_dc_charpointer("abc"), b"abc")

    def test_as_dc_charpointer_passes_null_through(self):
        self.assertIs(cutil.as_dc_charpointer(ffi.NULL), ffi.NULL)
        self.assertIs(cutil.as_dc_charpointer(None), ffi.NULL)

    def test_from_dc_charpointer(self):
        pointer = object()
        ffi.string.return_value = b"text"
        self.assertEqual(cutil.from_dc_charpointer(pointer), "text")

    def test_from_dc_charpointer_null_raises(self):
        with self.assertRaises(ValueError):
            cutil.from_dc_charpointer(ffi.NULL)

    def test_from_optional_dc_charpointer(self):
        ffi.string.return_value = b"text"
        self.assertEqual(cutil.from_optional_dc_charpointer(object()), "text")
        self.assertIsNone(cutil.from_optional_dc_charpointer(ffi.NULL))


class Arrays(unittest.TestCase):
    def setUp(self):
        lib.dc_array_get_cnt.return_value = 2
        lib.dc_array_get_id.side_effect = [10, 20]

    def test_iter_array_constructs_each_item(self):
        self.assertEqual(list(cutil.iter_array("array", lambda i: i * 2)), [20, 40])

    def test_iter_array_over_an_empty_array(self):
        lib.dc_array_get_cnt.return_value = 0
        self.assertEqual(list(cutil.iter_array("array", lambda i: i)), [])


class Lot(unittest.TestCase):
    def setUp(self):
        self.lot = cutil.DCLot("handle")

    def test_id_state_and_texts(self):
        lib.dc_lot_get_id.return_value = 5
        lib.dc_lot_get_state.return_value = "state"
        lib.dc_lot_get_text1_meaning.return_value = "meaning"
        ffi.string.return_value = b"text"
        self.assertEqual(self.lot.id(), 5)
        self.assertEqual(self.lot.state(), "state")
        self.assertEqual(self.lot.text1(), "text")
        self.assertEqual(self.lot.text1_meaning(), "meaning")
        self.assertEqual(self.lot.text2(), "text")

    def test_timestamp_zero_is_none(self):
        lib.dc_lot_get_timestamp.return_value = 0
        self.assertIsNone(self.lot.timestamp())

    def test_timestamp_is_utc(self):
        lib.dc_lot_get_timestamp.return_value = 1000
        self.assertEqual(self.lot.timestamp(), datetime.fromtimestamp(1000, timezone.utc))


class Hookspec(unittest.TestCase):
    def test_every_hook_is_a_marker(self):
        from deltachat import hookspec

        classes = [hookspec.PerAccount]
        if hasattr(hookspec, "Global"):
            classes.append(hookspec.Global)
        hooks = [
            name
            for cls in classes
            for name in dir(cls)
            if not name.startswith("_") and callable(getattr(cls, name))
        ]
        self.assertTrue(hooks)
        for cls in classes:
            for name in dir(cls):
                if name.startswith("_"):
                    continue
                attribute = getattr(cls, name)
                self.assertTrue(
                    callable(attribute), f"{cls.__name__}.{name} is not a hook"
                )


if __name__ == "__main__":
    unittest.main()
