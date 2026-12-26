#!/usr/bin/env python3
"""Tests for scripts/check-divergences.py.

The divergence check is what keeps the AGENTS.md table honest, and it spent a
week red on main because its table reader could not represent a top-level file
without an extension. A check nobody can satisfy is a check that gets ignored, so
it carries its own check.

    python3 -m unittest discover -s scripts -p 'test_*.py'

No `if __name__ == "__main__"` guard: the coverage gate counts this file in its
total figure, and a guard is a branch only one of whose arms can run.
"""

import importlib.util
import io
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("check_divergences", HERE / "check-divergences.py")
check_divergences = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_divergences)

TABLE = """# Rules

## Divergences from upstream

| Path | Change | Why |
| --- | --- | --- |
| `scripts/mine.py` | new script | ours |
| `MAINTAINERS` | new file | the maintainer entry |
| `repository setting` | `jsonrpc.yml` disabled | a setting, not a path |
| `AGENTS.md` | new file | the rules |

## After the table

| `scripts/ignored.py` | not in the divergence section |
"""


class Table(unittest.TestCase):
    def test_paths_in_the_first_column(self):
        self.assertEqual(
            check_divergences.listed_paths(TABLE),
            ["scripts/mine.py", "MAINTAINERS", "AGENTS.md"],
        )

    def test_a_top_level_file_without_a_dot_is_a_path(self):
        # MAINTAINERS and CONTRIBUTORS have neither a slash nor a dot; the
        # table could not list them until the reader asked the tree.
        self.assertTrue(check_divergences.is_path_token("MAINTAINERS"))
        self.assertTrue(check_divergences.is_path_token("CONTRIBUTORS"))

    def test_words_that_are_not_paths(self):
        self.assertFalse(check_divergences.is_path_token("Maintained"))
        self.assertFalse(check_divergences.is_path_token("no-such-file"))

    def test_a_table_without_the_heading_is_an_error(self):
        with self.assertRaises(SystemExit):
            check_divergences.listed_paths("# Rules only\n")


class Git(unittest.TestCase):
    def test_changed_paths_against_a_real_ref(self):
        # upstream/main is what the gate itself needs, so the test needs it too;
        # a missing ref fails here the same way it fails there, with the fetch
        # command in the message.
        changed = check_divergences.changed_paths("upstream/main")
        self.assertIn("scripts/check-divergences.py", changed)

    def test_a_missing_ref_says_how_to_fetch_it(self):
        with self.assertRaises(SystemExit) as raised:
            check_divergences.changed_paths("refs/remotes/nonexistent/main")
        self.assertIn("Fetch upstream first", str(raised.exception))


class Gate(unittest.TestCase):
    def setUp(self):
        self.saved = (
            check_divergences.AGENTS,
            check_divergences.REPO,
            check_divergences.changed_paths,
            check_divergences.listed_paths,
        )
        self.temporary = tempfile.TemporaryDirectory()
        check_divergences.REPO = Path(self.temporary.name)
        check_divergences.AGENTS = check_divergences.REPO / "AGENTS.md"
        check_divergences.AGENTS.write_text(TABLE)

    def tearDown(self):
        (
            check_divergences.AGENTS,
            check_divergences.REPO,
            check_divergences.changed_paths,
            check_divergences.listed_paths,
        ) = self.saved
        self.temporary.cleanup()

    def run_main(self, changed, listed=None):
        check_divergences.changed_paths = lambda ref: changed
        if listed is not None:
            check_divergences.listed_paths = lambda text: listed
        out, err = io.StringIO(), io.StringIO()
        argv = check_divergences.sys.argv
        check_divergences.sys.argv = ["check-divergences.py"]
        try:
            with redirect_stdout(out), redirect_stderr(err):
                status = check_divergences.main()
        finally:
            check_divergences.sys.argv = argv
        return status, out.getvalue(), err.getvalue()

    def test_everything_listed_passes(self):
        status, out, err = self.run_main(["scripts/mine.py", "AGENTS.md"])
        self.assertEqual(status, 0, err)
        self.assertIn("OK: all 2 paths", out)

    def test_an_unlisted_path_fails_and_is_named(self):
        status, _, err = self.run_main(["scripts/mine.py", "scripts/new.py"])
        self.assertEqual(status, 1)
        self.assertIn("without a row", err)
        self.assertIn("scripts/new.py", err)

    def test_a_stale_row_is_reported_without_failing(self):
        status, _, err = self.run_main(["scripts/mine.py"], listed=["scripts/mine.py", "scripts/gone.py"])
        self.assertEqual(status, 0)
        self.assertIn("scripts/gone.py is in the table but no longer differs", err)

    def test_running_the_file_as_a_program_exits_with_its_status(self):
        argv = check_divergences.sys.argv
        check_divergences.sys.argv = ["check-divergences.py", "--help"]
        try:
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(HERE / "check-divergences.py"), run_name="__main__")
        finally:
            check_divergences.sys.argv = argv
        self.assertEqual(raised.exception.code, 0)
