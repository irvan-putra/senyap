"""A stand-in for the three `distutils` modules `_build.py` uses.

`python/src/deltachat/_build.py` imports `distutils.ccompiler`,
`distutils.log` and `distutils.sysconfig` because it runs at build time, where
setuptools provides them. Python 3.13 removed `distutils` from the standard
library, so importing that file in a test on 3.13 fails before any test runs.
The tests stand the compiler, the logger and the compiler customization in,
which is what they would have replaced anyway.
"""

import sys
import types
from unittest import mock


def install():
    """Install the stand-ins once and return them."""
    if "distutils" in sys.modules:
        return sys.modules["distutils"]

    distutils = types.ModuleType("distutils")
    ccompiler = types.ModuleType("distutils.ccompiler")
    ccompiler.new_compiler = mock.MagicMock(name="new_compiler")
    log = types.ModuleType("distutils.log")
    log.set_verbosity = mock.MagicMock(name="set_verbosity")
    log.INFO = 20
    sysconfig = types.ModuleType("distutils.sysconfig")
    sysconfig.customize_compiler = mock.MagicMock(name="customize_compiler")

    distutils.ccompiler = ccompiler
    distutils.log = log
    distutils.sysconfig = sysconfig
    sys.modules["distutils"] = distutils
    sys.modules["distutils.ccompiler"] = ccompiler
    sys.modules["distutils.log"] = log
    sys.modules["distutils.sysconfig"] = sysconfig
    return distutils
