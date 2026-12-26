"""Tests for the npm package scripts under deltachat-rpc-server/npm-package.

These run at import time, chdir to their own directory and shell out to cargo,
rustc, node and npm, so each one is executed with its working directory held in
a throwaway tree and its commands mocked: what is checked is the package it
writes, the binary it copies, and the refusals, not the toolchain.
"""

import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
NPM = HERE.parent / "deltachat-rpc-server" / "npm-package"
SCRIPTS = NPM / "scripts"

sys.path.insert(0, str(NPM))
sys.path.insert(0, str(SCRIPTS))

import src.convert_platform as convert_platform  # noqa: E402

try:
    import tomllib
except ModuleNotFoundError:
    # The package scripts read Cargo.toml with tomllib, which Python 3.10 has not
    # got. CI runs 3.13 and reads the real one; here a reader for the one key the
    # scripts take stands in, so the scripts are still exercised rather than
    # skipped, and a version this reader cannot find fails the test that checks it.
    import re
    import types

    tomllib = types.ModuleType("tomllib")

    def _load(file):
        text = file.read().decode("utf-8") if isinstance(file.read(0), bytes) else ""
        match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        if not match:
            raise ValueError("no version in this TOML")
        return {"package": {"version": match.group(1)}}

    tomllib.load = _load
    sys.modules["tomllib"] = tomllib

CARGO_TOML = '[package]\nname = "deltachat-rpc-server"\nversion = "2.70.0"\n'


def rustc(stdout: bytes):
    """A stand-in for `subprocess.run` whose command printed `stdout`."""
    return mock.Mock(return_value=mock.Mock(stdout=stdout))


class Tree(unittest.TestCase):
    """A throwaway npm-package tree, with the scripts' chdir held still."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.scripts = self.root / "npm-package" / "scripts"
        self.scripts.mkdir(parents=True)
        (self.root / "Cargo.toml").write_text(CARGO_TOML)
        self.saved = pathlib.Path.cwd()
        self.saved_path = list(sys.path)

    def tearDown(self):
        os.chdir(self.saved)
        sys.path[:] = self.saved_path
        self.directory.cleanup()

    def run_script(self, name, argv, run=None, out=None):
        """Run one script as its own program, with its directory held still.

        The output is written into `out` when a test needs it after the script
        has exited, which is how the refusals are read.
        """
        source = (SCRIPTS / name).read_text()
        namespace = {"__name__": "__main__", "__file__": str(SCRIPTS / name)}
        sys.argv = [name, *argv]
        sys.path.insert(0, str(NPM))
        sys.path.insert(0, str(SCRIPTS))
        os.chdir(self.scripts)
        out = out if out is not None else io.StringIO()
        with mock.patch("os.chdir"), mock.patch("subprocess.run", run or mock.Mock()), redirect_stdout(out):
            exec(compile(source, str(SCRIPTS / name), "exec"), namespace)
        return out.getvalue()

    def binary(self, target, name="deltachat-rpc-server"):
        path = self.root / "target" / target / "release" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("binary")
        return path

    def package_json(self, target):
        return json.loads((self.scripts / "platform_package" / target / "package.json").read_text())


class ConvertPlatform(unittest.TestCase):
    def test_cpu_architectures_node_knows(self):
        self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("x86_64"), "x64")
        self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("i686"), "ia32")
        self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("aarch64"), "arm64")
        self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("armv7"), "arm")
        self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("arm"), "arm")

    def test_an_unknown_architecture_is_passed_through_with_a_warning(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(convert_platform.convert_cpu_arch_to_npm_cpu_arch("riscv64"), "riscv64")
        self.assertIn("might not be known by nodejs", out.getvalue())

    def test_operating_systems_node_knows(self):
        self.assertEqual(convert_platform.convert_os_to_npm_os("windows"), "win32")
        self.assertEqual(convert_platform.convert_os_to_npm_os("darwin"), "darwin")
        self.assertEqual(convert_platform.convert_os_to_npm_os("linux"), "linux")
        self.assertEqual(convert_platform.convert_os_to_npm_os("android"), "android")
        self.assertEqual(convert_platform.convert_os_to_npm_os("android-arm64"), "android")

    def test_an_unknown_operating_system_is_passed_through_with_a_warning(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(convert_platform.convert_os_to_npm_os("freebsd"), "freebsd")
        self.assertIn("might not be known by nodejs", out.getvalue())


class MakePackage(Tree):
    def make_package(self):
        import src.make_package as module

        return module


    def test_a_three_part_target_names_the_package(self):
        os.chdir(self.scripts)
        platform = self.scripts / "platform_package" / "x86_64-pc-windows-msvc"
        platform.mkdir(parents=True)
        self.make_package().write_package_json(str(platform), "x86_64-pc-windows-msvc", "deltachat-rpc-server.exe")
        document = json.loads((platform / "package.json").read_text())
        self.assertEqual(document["name"], "@deltachat/stdio-rpc-server-win32-x64")
        self.assertEqual(document["os"], ["win32"])
        self.assertEqual(document["cpu"], ["x64"])
        self.assertEqual(document["main"], "deltachat-rpc-server.exe")
        self.assertEqual(document["version"], "2.70.0")

    def test_a_four_part_target_drops_the_environment(self):
        os.chdir(self.scripts)
        platform = self.scripts / "platform_package" / "aarch64-linux-android"
        platform.mkdir(parents=True)
        self.make_package().write_package_json(str(platform), "aarch64-linux-android-gnu", "deltachat-rpc-server")
        document = json.loads((platform / "package.json").read_text())
        self.assertEqual(document["name"], "@deltachat/stdio-rpc-server-android-arm64")


class BuildPlatformPackage(Tree):
    def test_no_target_is_refused(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_script("build_platform_package.py", [])
        self.assertEqual(raised.exception.code, 1)

    def test_a_missing_build_is_refused(self):
        out = io.StringIO()
        with self.assertRaises(SystemExit) as raised:
            self.run_script("build_platform_package.py", ["x86_64-unknown-linux-gnu"], out=out)
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Did not find the build", out.getvalue())

    def test_the_binary_is_copied_and_a_package_written(self):
        target = "x86_64-unknown-linux-gnu"
        self.binary(target)
        self.run_script("build_platform_package.py", [target])
        copied = self.scripts / "platform_package" / target / "deltachat-rpc-server"
        self.assertEqual(copied.read_text(), "binary")
        self.assertEqual(self.package_json(target)["cpu"], ["x64"])

    def test_a_windows_build_takes_the_exe(self):
        target = "x86_64-pc-windows-msvc"
        self.binary(target, "deltachat-rpc-server.exe")
        # The package directories are made when they are missing and reused when
        # they are there, which a second run over the same tree takes.
        (self.scripts / "platform_package" / target).mkdir(parents=True)
        self.run_script("build_platform_package.py", [target])
        copied = self.scripts / "platform_package" / target / "deltachat-rpc-server.exe"
        self.assertEqual(copied.read_text(), "binary")


class PackBinary(Tree):
    def test_too_few_arguments_are_refused(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_script("pack_binary_for_platform.py", ["x86_64-unknown-linux-gnu"])
        self.assertEqual(raised.exception.code, 1)

    def test_a_target_rustc_does_not_know_is_refused(self):
        out = io.StringIO()
        with self.assertRaises(SystemExit) as raised:
            self.run_script(
                "pack_binary_for_platform.py",
                ["mips-unknown-linux", "b"],
                run=rustc(b"x86_64-unknown-linux-gnu\naarch64-apple-darwin\n"),
                out=out,
            )
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("is not known", out.getvalue())

    def test_the_binary_is_packed_read_only_and_executable(self):
        target = "aarch64-apple-darwin"
        run = rustc(b"x86_64-unknown-linux-gnu\naarch64-apple-darwin\n")
        source = self.root / "built" / "deltachat-rpc-server"
        source.parent.mkdir(parents=True)
        source.write_text("binary")
        self.run_script("pack_binary_for_platform.py", [target, str(source)], run=run)
        packed = self.scripts / "platform_package" / target / "deltachat-rpc-server"
        self.assertEqual(packed.read_text(), "binary")
        self.assertEqual(packed.stat().st_mode & 0o777, 0o555)
        self.assertEqual(self.package_json(target)["os"], ["darwin"])


    def test_a_second_pack_reuses_the_directories_it_made(self):
        target = "aarch64-apple-darwin"
        run = rustc(b"aarch64-apple-darwin\n")
        source = self.root / "built" / "deltachat-rpc-server"
        source.parent.mkdir(parents=True)
        source.write_text("binary")
        self.run_script("pack_binary_for_platform.py", [target, str(source)], run=run)
        # The packed binary is read-only, so the second run packs another one into
        # the directories the first made.
        other = self.root / "built" / "deltachat-rpc-server-second"
        other.write_text("binary")
        self.run_script("pack_binary_for_platform.py", [target, str(other)], run=run)
        self.assertEqual(self.package_json(target)["main"], "deltachat-rpc-server-second")


class MakeLocalDevVersion(Tree):
    def test_the_host_target_is_read_from_rustc(self):
        run = rustc(b"rustc 1.99.0\nhost: x86_64-unknown-linux-gnu\n")
        out = self.run_script("make_local_dev_version.py", [], run=run)
        self.assertIn("host target to build for is: x86_64-unknown-linux-gnu", out)

    def test_an_existing_platform_package_is_cleared_first(self):
        (self.scripts / "platform_package" / "stale").mkdir(parents=True)
        run = rustc(b"host: x86_64-unknown-linux-gnu\n")
        # The script removes the tree beside its own file, which is the real one
        # here; the removal is redirected to this test's throwaway tree so that
        # what is checked is that it happened, not which directory it named.
        real_rmtree = shutil.rmtree

        def remove_the_throwaway(path):
            real_rmtree(self.scripts / "platform_package")

        with mock.patch("shutil.rmtree", side_effect=remove_the_throwaway) as removed:
            self.run_script("make_local_dev_version.py", [], run=run)
        removed.assert_called_once()
        self.assertFalse((self.scripts / "platform_package" / "stale").exists())
        self.assertTrue((self.scripts / "platform_package").is_dir())

    def test_the_build_and_the_two_node_steps_are_run_in_order(self):
        calls = []

        def record(command, **kwargs):
            calls.append(command)
            return mock.Mock(stdout=b"host: x86_64-unknown-linux-gnu\n")

        self.run_script("make_local_dev_version.py", [], run=record)
        self.assertEqual(calls[0], ["rustc", "-vV"])
        self.assertEqual(calls[1], ["python", "scripts/build_platform_package.py", "x86_64-unknown-linux-gnu"])
        self.assertEqual(calls[2][:2], ["node", "scripts/update_optional_dependencies_and_version.js"])
        self.assertEqual(calls[3], ["npm", "i"])


if __name__ == "__main__":
    unittest.main()
