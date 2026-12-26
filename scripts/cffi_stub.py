"""A stand-in for the compiled `deltachat.capi` module.

The bindings in python/src/deltachat link against libdeltachat, so importing the
package needs a build of the Rust library. The tests that only exercise the
package's own Python logic install this first: it gives `ffi` and `lib` stand-ins
with the two attributes the code type-checks against, `CData` as a real class and
`ffi.gc` handing its pointer back the way the real one does.
"""

import sys
import types
from unittest import mock


class CData:
    """Stand-in for the cffi pointer type the code asserts on."""


def install():
    """Install the stand-in once and return it."""
    if "deltachat.capi" in sys.modules:
        return sys.modules["deltachat.capi"]
    module = types.ModuleType("deltachat.capi")
    ffi = mock.MagicMock()
    ffi.CData = CData
    ffi.gc = mock.MagicMock(side_effect=lambda obj, *args: obj)
    ffi.NULL = CData()
    module.ffi = ffi
    module.lib = mock.MagicMock()
    sys.modules["deltachat.capi"] = module
    return module
