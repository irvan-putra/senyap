"""Tests for the release scripts.

Both of them work on files in the repository root, so each test builds a small
tree in a temporary directory and runs the script there: nothing in the
checkout is touched, and `cargo` and `git` are stood in for.
"""

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent

# `check-dev-version.py` reads Cargo.toml with `tomllib`, which arrived in
# Python 3.11. The job runs 3.13 and uses the real one; an older local
# interpreter gets the backport under the same name.
try:  # pragma: no cover - which side runs depends on the interpreter
    import tomllib  # noqa: F401
except ImportError:  # pragma: no cover
    import tomli

    sys.modules["tomllib"] = tomli


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_dev_version = load("check_dev_version", "check-dev-version.py")
set_core_version = load("set_core_version", "set_core_version.py")


class InDirectory:
    """Run the body with the working directory moved."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.previous = os.getcwd()
        os.chdir(self.path)
        return self.path

    def __exit__(self, *exc):
        os.chdir(self.previous)


class CheckDevVersionTest(unittest.TestCase):
    def test_a_dev_version_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "Cargo.toml").write_text('[package]\nversion = "2.70.0-dev"\n')
            with InDirectory(tmp):
                check_dev_version.main()

    def test_a_released_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "Cargo.toml").write_text('[package]\nversion = "2.70.0"\n')
            with InDirectory(tmp):
                with self.assertRaises(SystemExit) as caught:
                    check_dev_version.main()
        self.assertEqual(caught.exception.code, 1)


class SetCoreVersionTest(unittest.TestCase):
    TOMLS = [
        "Cargo.toml",
        "deltachat-ffi/Cargo.toml",
        "deltachat-jsonrpc/Cargo.toml",
        "deltachat-jsonrpc-bindings/Cargo.toml",
        "deltachat-rpc-server/Cargo.toml",
        "deltachat-repl/Cargo.toml",
        "python/pyproject.toml",
        "deltachat-rpc-client/pyproject.toml",
    ]
    JSONS = [
        "deltachat-jsonrpc-bindings/typescript/package.json",
        "deltachat-rpc-server/npm-package/package.json",
    ]

    def make_tree(self, tmp, version="2.69.0-dev"):
        root = pathlib.Path(tmp)
        for name in self.TOMLS:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'[package]\nname = "x"\nversion = "{version}"\n')
        for name in self.JSONS:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"name": "x", "version": version}))
        (root / "CHANGELOG.md").write_text("# Changelog\n")
        return root

    def run_main(self, argv, tmp, check_return=0):
        with InDirectory(tmp):
            with mock.patch.object(sys, "argv", ["set_core_version"] + argv):
                with mock.patch.object(
                    set_core_version.subprocess, "call", return_value=check_return
                ) as call:
                    with mock.patch("builtins.print"):
                        set_core_version.main()
        return call

    def test_a_new_version_is_written_everywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp)
            call = self.run_main(["2.70.0-dev"], tmp)
            self.assertEqual(
                set_core_version.read_toml_version(str(root / "Cargo.toml")), "2.70.0-dev"
            )
            self.assertEqual(
                json.loads((root / self.JSONS[0]).read_text())["version"], "2.70.0-dev"
            )
            self.assertEqual((root / "release-date.in").read_text(), set_core_version.datetime.date.today().isoformat())
            self.assertEqual([c.args[0][0] for c in call.call_args_list], ["cargo", "git"])

    def test_a_release_version_needs_a_changelog_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_tree(tmp)
            with self.assertRaises(SystemExit) as caught:
                self.run_main(["2.70.0"], tmp)
        self.assertIn("CHANGELOG.md", str(caught.exception))

    def test_a_release_version_with_its_entry_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp)
            today = set_core_version.datetime.date.today().isoformat()
            (root / "CHANGELOG.md").write_text(f"# Changelog\n\n## [2.70.0] - {today}\n")
            self.run_main(["2.70.0"], tmp)
            self.assertEqual(set_core_version.read_toml_version(str(root / "Cargo.toml")), "2.70.0")

    def test_a_version_without_two_dots_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_tree(tmp)
            with self.assertRaises(SystemExit) as caught:
                self.run_main(["2.70"], tmp)
        self.assertIn("two dots", str(caught.exception))

    def test_no_argument_prints_the_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_tree(tmp)
            with InDirectory(tmp):
                with mock.patch.object(sys, "argv", ["set_core_version"]):
                    with mock.patch("builtins.print") as printed:
                        with self.assertRaises(SystemExit) as caught:
                            set_core_version.main()
        self.assertIn("need argument", str(caught.exception))
        printed_versions = [c.args[0] for c in printed.call_args_list if c.args]
        self.assertTrue(any("Cargo.toml: 2.69.0-dev" in line for line in printed_versions))

    def test_the_core_and_ffi_versions_must_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp)
            (root / "deltachat-ffi/Cargo.toml").write_text('[package]\nversion = "2.68.0-dev"\n')
            with self.assertRaises(AssertionError):
                self.run_main(["2.70.0-dev"], tmp)

    def test_a_file_without_a_version_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_tree(tmp)
            (root / "Cargo.toml").write_text('[package]\nname = "x"\n')
            with self.assertRaises(ValueError):
                set_core_version.read_toml_version(str(root / "Cargo.toml"))

    def test_a_missing_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AssertionError):
                set_core_version.read_json_version(str(pathlib.Path(tmp) / "nope.json"))


class EntryPointsTest(unittest.TestCase):
    """Each script runs when it is executed as a file, not imported."""

    def exec_as_main(self, filename, name):
        spec = importlib.util.spec_from_file_location("__main__", HERE / filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_check_dev_version_runs_as_a_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "Cargo.toml").write_text('[package]\nversion = "2.70.0-dev"\n')
            with InDirectory(tmp):
                self.exec_as_main("check-dev-version.py", "check_dev_version")

    def test_set_core_version_runs_as_a_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            SetCoreVersionTest().make_tree(tmp)
            with InDirectory(tmp):
                with mock.patch.object(sys, "argv", ["set_core_version"]):
                    with mock.patch("builtins.print"):
                        with self.assertRaises(SystemExit):
                            self.exec_as_main("set_core_version.py", "set_core_version")


if __name__ == "__main__":
    unittest.main()
