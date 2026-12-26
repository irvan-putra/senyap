"""Tests for the wheel builder.

The script builds a wheel from a `deltachat-rpc-server` binary and a tag, and
runs its work at import time, so each test sets up a throwaway tree, runs the
file the way the release job does, and reads the wheel it wrote.
"""

import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent

# The script reads Cargo.toml with `tomllib`, which arrived in Python 3.11.
# The job runs 3.13; an older local interpreter gets the backport.
try:  # pragma: no cover - which side runs depends on the interpreter
    import tomllib  # noqa: F401
except ImportError:  # pragma: no cover
    import tomli

    sys.modules["tomllib"] = tomli


def load(path):
    spec = importlib.util.spec_from_file_location("wheel_rpc_server", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_tree(tmp, version="2.70.0-dev"):
    root = pathlib.Path(tmp)
    (root / "Cargo.toml").write_text(f'[package]\nname = "deltachat-rpc-server"\nversion = "{version}"\n')
    (root / "LICENSE").write_text("license\n")
    (root / "deltachat-rpc-server").mkdir()
    (root / "deltachat-rpc-server" / "README.md").write_text("readme\n")
    (root / "deltachat-rpc-server" / "deltachat-rpc-server").write_text("")
    return root


class WheelScriptTest(unittest.TestCase):
    def build(self, arch, version="2.70.0-dev"):
        directory = tempfile.TemporaryDirectory()
        root = make_tree(directory.name, version)
        previous = pathlib.Path.cwd()
        os.chdir(root)
        try:
            with mock.patch.object(
                sys, "argv", ["wheel-rpc-server.py", arch, "deltachat-rpc-server/deltachat-rpc-server"]
            ):
                script = load(HERE / "wheel-rpc-server.py")
        finally:
            os.chdir(previous)
        return directory, root, script

    def test_a_linux_wheel_carries_the_binary_and_its_metadata(self):
        directory, root, script = self.build("x86_64-linux")
        try:
            wheels = list(root.glob("*.whl"))
            self.assertEqual(len(wheels), 1)
            self.assertEqual(
                wheels[0].name,
                "deltachat_rpc_server-2.70.0.dev0-py3-none-"
                "manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_1_x86_64.whl",
            )
            with zipfile.ZipFile(wheels[0]) as archive:
                names = archive.namelist()
                self.assertIn("deltachat_rpc_server/deltachat-rpc-server", names)
                self.assertIn("deltachat_rpc_server/LICENSE", names)
                self.assertIn("deltachat_rpc_server/README.md", names)
                metadata = archive.read("deltachat_rpc_server-2.70.0.dev0.dist-info/METADATA").decode()
                self.assertIn("Version: 2.70.0.dev0", metadata)
                self.assertIn("readme", metadata)
                wheel_metadata = archive.read(
                    "deltachat_rpc_server-2.70.0.dev0.dist-info/WHEEL"
                ).decode()
                self.assertIn("Tag: py3-none-manylinux_2_17_x86_64", wheel_metadata)
                self.assertIn("Tag: py3-none-musllinux_1_1_x86_64", wheel_metadata)
                entry_points = archive.read(
                    "deltachat_rpc_server-2.70.0.dev0.dist-info/entry_points.txt"
                ).decode()
                self.assertIn("deltachat-rpc-server = deltachat_rpc_server:main", entry_points)
                runner = archive.read("deltachat_rpc_server/__init__.py").decode()
                self.assertIn("os.execv", runner)
        finally:
            directory.cleanup()

    def test_a_windows_wheel_uses_the_exe_name_and_a_subprocess(self):
        directory, root, script = self.build("win64")
        try:
            wheels = list(root.glob("*.whl"))
            self.assertEqual(len(wheels), 1)
            self.assertEqual(
                wheels[0].name, "deltachat_rpc_server-2.70.0.dev0-py3-none-win_amd64.whl"
            )
            with zipfile.ZipFile(wheels[0]) as archive:
                self.assertIn(
                    "deltachat_rpc_server/deltachat-rpc-server.exe", archive.namelist()
                )
                runner = archive.read("deltachat_rpc_server/__init__.py").decode()
                self.assertIn("subprocess.call", runner)
        finally:
            directory.cleanup()

    def test_an_android_tag_is_kept_as_one_platform(self):
        directory, root, script = self.build("arm64-v8a-android")
        try:
            wheels = list(root.glob("*.whl"))
            self.assertEqual(
                wheels[0].name, "deltachat_rpc_server-2.70.0.dev0-py3-none-android_21_arm64_v8a.whl"
            )
            with zipfile.ZipFile(wheels[0]) as archive:
                wheel_metadata = archive.read(
                    "deltachat_rpc_server-2.70.0.dev0.dist-info/WHEEL"
                ).decode()
                self.assertIn("Tag: py3-none-android_21_arm64_v8a", wheel_metadata)
        finally:
            directory.cleanup()

    def test_the_architectures_are_the_ones_the_release_job_asks_for(self):
        directory, root, script = self.build("x86_64-linux")
        try:
            self.assertEqual(script.arch2tags["arm64-v8a-android"], "android_21_arm64_v8a")
            self.assertEqual(script.arch2tags["x86_64-android"], "android_21_x86_64")
            self.assertEqual(script.arch2tags["win64"], "win_amd64")
            self.assertEqual(script.wheel_contents("py3-none-a.b"), "Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: py3-none-a\nTag: py3-none-b\n")
        finally:
            directory.cleanup()

    def test_an_unknown_architecture_is_refused(self):
        with self.assertRaises(KeyError):
            self.build("sparc-solaris")


if __name__ == "__main__":
    unittest.main()
