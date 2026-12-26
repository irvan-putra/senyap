"""Tests for the package's build script.

`_build.py` runs at build time: it asks the compiler for the flags of an
installed libdeltachat, preprocesses `deltachat.h` to find the function
declarations, and hands the result to CFFI. The gate measures it like any
other file, so the compiler, pkgconfig and CFFI are stood in for here and the
script's own decisions are what the tests check.
"""

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import pkgconfig

from cffi_stub import install as _install_capi_stub
from distutils_stub import install as _install_distutils_stub

_install_capi_stub()
# Python 3.13 has no distutils, and _build.py imports it at build time. The
# stand-in is what the tests replace the compiler with anyway.
_install_distutils_stub()

from deltachat import _build  # noqa: E402


class DistutilsStubTest(unittest.TestCase):
    def test_install_is_idempotent(self):
        import distutils_stub

        self.assertIs(distutils_stub.install(), distutils_stub.install())
        self.assertIs(sys.modules["distutils"].ccompiler, sys.modules["distutils.ccompiler"])


class LocalBuildFlagsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        (self.root / "target" / "debug").mkdir(parents=True)
        (self.root / "target" / "debug" / "libdeltachat.a").write_text("")
        (self.root / "deltachat-ffi").mkdir()

    def tearDown(self):
        self.directory.cleanup()

    def test_linux_flags_point_at_the_checkout(self):
        with mock.patch.object(_build.platform, "system", return_value="Linux"):
            flags = _build.local_build_flags(str(self.root), "debug")
        self.assertEqual(flags["libraries"], ["rt", "dl", "m"])
        self.assertEqual(flags["extra_link_args"], [])
        self.assertEqual(
            flags["extra_objects"], [os.path.join(str(self.root), "target", "debug", "libdeltachat.a")]
        )
        self.assertEqual(flags["include_dirs"], [os.path.join(str(self.root), "deltachat-ffi")])

    def test_macos_flags_add_the_frameworks(self):
        with mock.patch.object(_build.platform, "system", return_value="Darwin"):
            flags = _build.local_build_flags(str(self.root), "debug")
        self.assertEqual(flags["libraries"], ["resolv", "dl"])
        self.assertIn("CoreFoundation", flags["extra_link_args"])
        self.assertIn("Security", flags["extra_link_args"])

    def test_another_system_is_refused(self):
        with mock.patch.object(_build.platform, "system", return_value="Windows"):
            with self.assertRaises(NotImplementedError):
                _build.local_build_flags(str(self.root), "debug")

    def test_the_cargo_target_directory_wins_over_the_checkout(self):
        elsewhere = self.root / "cargo"
        (elsewhere / "release").mkdir(parents=True)
        (elsewhere / "release" / "libdeltachat.a").write_text("")
        with mock.patch.object(_build.platform, "system", return_value="Linux"):
            with mock.patch.dict(os.environ, {"CARGO_TARGET_DIR": str(elsewhere)}):
                flags = _build.local_build_flags(str(self.root), "release")
        self.assertEqual(
            flags["extra_objects"], [str(elsewhere / "release" / "libdeltachat.a")]
        )

    def test_a_missing_library_is_an_error(self):
        with mock.patch.object(_build.platform, "system", return_value="Linux"):
            with self.assertRaises(AssertionError):
                _build.local_build_flags(str(self.root), "release")


class SystemBuildFlagsTest(unittest.TestCase):
    def test_the_flags_come_from_pkgconfig(self):
        with mock.patch.object(pkgconfig, "parse", return_value={"libraries": ["deltachat"]}) as parse:
            flags = _build.system_build_flags()
        parse.assert_called_once_with("deltachat")
        self.assertEqual(flags, {"libraries": ["deltachat"]})


class CompilerTest(unittest.TestCase):
    def fake_compiler(self):
        compiler = mock.Mock()
        return compiler

    def test_extract_functions_preprocesses_the_header(self):
        compiler = self.fake_compiler()

        def preprocess(source, output_file, include_dirs, macros):
            pathlib.Path(output_file).write_text("int dc_open(void);\n")

        compiler.preprocess.side_effect = preprocess
        with mock.patch.object(_build.distutils.ccompiler, "new_compiler", return_value=compiler):
            with mock.patch.object(_build.distutils.sysconfig, "customize_compiler"):
                text = _build.extract_functions({"include_dirs": ["/include"]})
        self.assertIn("dc_open", text)
        kwargs = compiler.preprocess.call_args.kwargs
        self.assertEqual(kwargs["include_dirs"], ["/include"])
        self.assertEqual(kwargs["macros"], [("PY_CFFI", "1")])

    def test_find_header_compiles_and_runs_the_probe(self):
        compiler = self.fake_compiler()
        with mock.patch.object(_build.distutils.ccompiler, "new_compiler", return_value=compiler):
            with mock.patch.object(_build.distutils.sysconfig, "customize_compiler"):
                with mock.patch.object(
                    _build.subprocess, "check_output", return_value=b"/include/deltachat.h\n"
                ) as run:
                    header = _build.find_header({"include_dirs": ["/include"]})
        self.assertEqual(header, b"/include/deltachat.h\n")
        compiler.compile.assert_called_once()
        compiler.link_executable.assert_called_once()
        run.assert_called_once()

    def test_extract_defines_keeps_only_the_prefixed_ones(self):
        header = tempfile.NamedTemporaryFile("w", suffix=".h", delete=False)
        header.write(
            "#define DC_MSG_TEXT 10\n"
            "#define DC_QR_ASK_VERIFYCONTACT 11\n"
            "#define SOMETHING_ELSE 12\n"
            "#define DC_NOT_WITH_A_VALUE\n"
            "int dc_open(void);\n"
        )
        header.close()
        try:
            with mock.patch.object(_build, "find_header", return_value=header.name):
                defines = _build.extract_defines({"include_dirs": []})
        finally:
            os.unlink(header.name)
        self.assertEqual(defines, "#define DC_MSG_TEXT ...\n#define DC_QR_ASK_VERIFYCONTACT ...")


class FFIBuilderTest(unittest.TestCase):
    def builder(self, environment):
        ffi = mock.Mock()
        with mock.patch.object(_build.cffi, "FFI", return_value=ffi):
            with mock.patch.dict(os.environ, environment, clear=False):
                with mock.patch.object(_build, "extract_functions", return_value="int dc_open(void);"):
                    with mock.patch.object(_build, "extract_defines", return_value="#define DC_MSG_TEXT ..."):
                        with mock.patch.object(
                            _build, "local_build_flags", return_value={"libraries": ["deltachat"]}
                        ) as local:
                            with mock.patch.object(
                                _build, "system_build_flags", return_value={"libraries": ["system"]}
                            ) as system:
                                result = _build.ffibuilder()
        return result, ffi, local, system

    def test_a_checkout_build_uses_the_local_flags(self):
        result, ffi, local, system = self.builder({"DCC_RS_DEV": "/checkout", "DCC_RS_TARGET": "debug"})
        self.assertIs(result, ffi)
        local.assert_called_once_with("/checkout", "debug")
        system.assert_not_called()
        ffi.set_source.assert_called_once()
        self.assertEqual(ffi.set_source.call_args.args[0], "deltachat.capi")

    def test_an_installed_build_uses_pkgconfig(self):
        environment = {k: v for k, v in os.environ.items() if k != "DCC_RS_DEV"}
        with mock.patch.dict(os.environ, environment, clear=True):
            result, ffi, local, system = self.builder({})
        local.assert_not_called()
        system.assert_called_once_with()

    def test_the_release_target_is_the_default(self):
        with mock.patch.object(_build, "local_build_flags", return_value={}) as local:
            with mock.patch.dict(os.environ, {"DCC_RS_DEV": "/checkout"}, clear=True):
                with mock.patch.object(_build.cffi, "FFI", return_value=mock.Mock()):
                    with mock.patch.object(_build, "extract_functions", return_value=""):
                        with mock.patch.object(_build, "extract_defines", return_value=""):
                            _build.ffibuilder()
        local.assert_called_once_with("/checkout", "release")

    def test_the_entry_point_compiles_the_builder(self):
        """Running the file as a script builds and compiles the extension.

        The module body runs in a fresh namespace, so the compiler and CFFI are
        stood in for where they live rather than through this module's names.
        """
        import importlib.util

        directory = tempfile.TemporaryDirectory()
        root = pathlib.Path(directory.name)
        (root / "target" / "release").mkdir(parents=True)
        (root / "target" / "release" / "libdeltachat.a").write_text("")
        (root / "deltachat-ffi").mkdir()
        header = root / "deltachat.h"
        header.write_text("#define DC_MSG_TEXT 10\n")

        compiler = mock.Mock()

        def preprocess(source, output_file, include_dirs, macros):
            pathlib.Path(output_file).write_text("int dc_open(void);\n")

        compiler.preprocess.side_effect = preprocess
        builder = mock.Mock()
        path = pathlib.Path(_build.__file__)
        spec = importlib.util.spec_from_file_location("__main__", path)
        module = importlib.util.module_from_spec(spec)
        try:
            with mock.patch.object(_build.distutils.ccompiler, "new_compiler", return_value=compiler):
                with mock.patch.object(_build.distutils.sysconfig, "customize_compiler"):
                    with mock.patch.object(
                        _build.subprocess, "check_output", return_value=str(header).encode()
                    ):
                        with mock.patch.object(_build.cffi, "FFI", return_value=builder):
                            with mock.patch.dict(os.environ, {"DCC_RS_DEV": str(root)}):
                                spec.loader.exec_module(module)
        finally:
            directory.cleanup()
        builder.compile.assert_called_once()
        self.assertTrue(builder.compile.call_args.kwargs["verbose"])
        self.assertTrue(str(builder.compile.call_args.kwargs["tmpdir"]).endswith(os.path.join("deltachat", "..")))
        self.assertIn("int dc_open(void);\n", [call.args[0] for call in builder.cdef.call_args_list])


if __name__ == "__main__":
    unittest.main()
