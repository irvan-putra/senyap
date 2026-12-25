#!/usr/bin/env python3
"""Tests for scripts/check-coverage.py.

The coverage gate is the thing that decides whether every other check is enough,
so it carries its own check: a gate that silently passes is worse than no gate.
The file name has a dash and cannot be imported as a module, so it is loaded by
path.

    python3 scripts/test_check_coverage.py
"""

import importlib.util
import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("check_coverage", HERE / "check-coverage.py")
check_coverage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_coverage)


def entry(filename, **measures):
    """One llvm-cov file entry; measures are (covered, count) pairs."""
    summary = {}
    for measure in check_coverage.MEASURES:
        covered, count = measures.get(measure, (0, 0))
        summary[measure] = {
            "count": count,
            "covered": covered,
            "percent": 100.0 if count == 0 else covered * 100 / count,
        }
    return {"filename": filename, "summary": summary}


def full(filename, n=10):
    """An entry that is fully covered on every measure."""
    return entry(filename, **{measure: (n, n) for measure in check_coverage.MEASURES})


def document(files):
    return {"data": [{"files": files, "totals": {}}]}


class Paths(unittest.TestCase):
    def test_test_directories(self):
        for filename in [
            "/repo/src/tests/mod.rs",
            "/repo/src/receive_imf/tests/helpers.rs",
            "/repo/deltachat-jsonrpc/tests/test_api.rs",
            "/repo/benches/bench.rs",
            "/repo/examples/example.rs",
            "/repo/fuzz/fuzz_targets/target.rs",
        ]:
            self.assertTrue(check_coverage.is_test_file(filename), filename)

    def test_test_file_names(self):
        for filename in [
            "/repo/src/imap/imap_tests.rs",
            "/repo/src/smtp/smtp_tests.rs",
            "/repo/src/tests.rs",
        ]:
            self.assertTrue(check_coverage.is_test_file(filename), filename)

    def test_product_files(self):
        for filename in [
            "/repo/src/imap.rs",
            "/repo/src/receive_imf/receive_imf.rs",
            "/repo/src/chat/test_utils.rs",
            "/repo/src/configure.rs",
        ]:
            self.assertFalse(check_coverage.is_test_file(filename), filename)

    def test_a_directory_named_like_a_test_file_is_not_a_test_file(self):
        self.assertFalse(check_coverage.is_test_file("/repo/src/_tests/real.rs"))


class Figures(unittest.TestCase):
    def test_total_and_product_only_differ_by_test_files(self):
        files = [
            full("/repo/src/lib.rs", 10),
            full("/repo/src/imap/imap_tests.rs", 90),
        ]
        measured = check_coverage.figures(files)
        self.assertEqual(measured["total"]["lines"], (100, 100))
        self.assertEqual(measured["product-only"]["lines"], (10, 10))

    def test_measures_are_summed_separately(self):
        files = [
            entry("/repo/src/a.rs", lines=(3, 4), branches=(1, 2), functions=(2, 2), regions=(5, 8)),
            entry("/repo/src/b.rs", lines=(4, 4), branches=(2, 2), functions=(0, 1), regions=(3, 3)),
        ]
        measured = check_coverage.figures(files)["total"]
        self.assertEqual(measured["lines"], (7, 8))
        self.assertEqual(measured["branches"], (3, 4))
        self.assertEqual(measured["functions"], (2, 3))
        self.assertEqual(measured["regions"], (8, 11))

    def test_missing_measure_is_an_error_not_a_pass(self):
        broken = {"filename": "/repo/src/a.rs", "summary": {"lines": {"count": 1, "covered": 1}}}
        with self.assertRaises(KeyError):
            check_coverage.summarise([broken])

    def test_empty_counts_are_complete(self):
        self.assertEqual(check_coverage.percent(0, 0), 100.0)
        self.assertEqual(check_coverage.percent(1, 4), 25.0)


class Report(unittest.TestCase):
    def test_every_figure_is_listed(self):
        rows, short = check_coverage.report(check_coverage.figures([full("/repo/src/a.rs")]))
        self.assertEqual(len(rows), 8)
        self.assertEqual(short, [])
        self.assertIn("total        lines", rows[0])
        self.assertIn("product-only regions (instructions)", rows[7])

    def test_a_short_product_figure_is_named(self):
        files = [entry("/repo/src/a.rs", lines=(9, 10))]
        _, short = check_coverage.report(check_coverage.figures(files))
        named = {(figure, measure) for figure, measure, *_ in short}
        self.assertIn(("total", "lines"), named)
        self.assertIn(("product-only", "lines"), named)


class Gate(unittest.TestCase):
    def run_gate(self, content, name="coverage-summary.json"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            if content is not None:
                path.write_text(content if isinstance(content, str) else json.dumps(content))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = check_coverage.main(["check-coverage.py", str(path)])
        return status, out.getvalue(), err.getvalue()

    def test_all_eight_at_100_passes(self):
        status, out, err = self.run_gate(document([full("/repo/src/a.rs"), full("/repo/src/a_tests.rs")]))
        self.assertEqual(status, 0, err)
        self.assertIn("all eight figures are 100", out)

    def test_one_uncovered_line_fails_and_names_the_figure(self):
        status, _, err = self.run_gate(document([entry("/repo/src/a.rs", lines=(9, 10))]))
        self.assertEqual(status, 1)
        self.assertIn("2 of 8 figures are below 100", err)
        self.assertIn("product-only", err)
        self.assertIn("1 of 10 uncovered", err)

    def test_the_product_figure_is_judged_apart_from_the_total(self):
        # Test files are covered by definition, so a gap in one product file
        # shows up smaller in the total than in the product-only figure. Both
        # are below 100 here, and the failure has to name both: a gate that
        # only looked at the total would pass long after the product rotted.
        files = [
            entry("/repo/src/a.rs", branches=(7, 8)),
            full("/repo/src/a_tests.rs", 100),
        ]
        status, _, err = self.run_gate(document(files))
        self.assertEqual(status, 1)
        self.assertIn("total        branches                 99.07%", err)
        self.assertIn("product-only branches                 87.50%", err)

    def test_a_test_file_alone_does_not_make_a_product_gap_pass(self):
        # Every measure of the product file is short; the test file is
        # complete. The gate must still fail, and name every figure.
        files = [
            entry("/repo/src/a.rs", lines=(1, 2), branches=(0, 2), functions=(1, 3), regions=(2, 9)),
            full("/repo/src/a_tests.rs", 500),
        ]
        status, _, err = self.run_gate(document(files))
        self.assertEqual(status, 1)
        self.assertIn("8 of 8 figures are below 100", err)

    def test_a_missing_report_fails_loudly(self):
        status, _, err = self.run_gate(None)
        self.assertEqual(status, 2)
        self.assertIn("does not exist", err)

    def test_a_broken_report_fails_loudly(self):
        status, _, err = self.run_gate("{not json")
        self.assertEqual(status, 2)
        self.assertIn("not an llvm-cov summary", err)

    def test_a_report_that_measures_nothing_fails_loudly(self):
        status, _, err = self.run_gate(document([]))
        self.assertEqual(status, 2)
        self.assertIn("measures no files", err)

    def test_a_report_without_a_measure_fails_loudly(self):
        files = [{"filename": "/repo/src/a.rs", "summary": {"lines": {"count": 1, "covered": 1}}}]
        status, _, err = self.run_gate(document(files))
        self.assertEqual(status, 2)
        self.assertIn("no 'branches' in its summary", err)

    def test_the_report_path_defaults_to_the_working_directory(self):
        self.assertEqual(check_coverage.DEFAULT_REPORT, "coverage-summary.json")


class CommandLine(unittest.TestCase):
    """Run the gate the way the workflow runs it, so its exit status is tested too."""

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(HERE / "check-coverage.py"), *args],
            capture_output=True,
            text=True,
        )

    def test_a_complete_report_exits_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-summary.json"
            path.write_text(json.dumps(document([full("/repo/src/a.rs")])))
            result = self.run_script(str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("all eight figures are 100", result.stdout)

    def test_a_short_report_exits_one(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-summary.json"
            path.write_text(json.dumps(document([entry("/repo/src/a.rs", lines=(1, 2))])))
            result = self.run_script(str(path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("figures are below 100", result.stderr)

    def test_a_missing_report_exits_two(self):
        result = self.run_script("/nonexistent/coverage-summary.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not exist", result.stderr)

    def test_running_the_file_as_a_program_exits_with_the_gate_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-summary.json"
            path.write_text(json.dumps(document([entry("/repo/src/a.rs", lines=(1, 2))])))
            argv = sys.argv
            sys.argv = ["check-coverage.py", str(path)]
            try:
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    runpy.run_path(str(HERE / "check-coverage.py"), run_name="__main__")
            finally:
                sys.argv = argv
        self.assertEqual(raised.exception.code, 1)

    def test_the_default_report_name_is_used_without_an_argument(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-summary.json"
            path.write_text(json.dumps(document([full("/repo/src/a.rs")])))
            result = subprocess.run(
                [sys.executable, str(HERE / "check-coverage.py")],
                capture_output=True,
                text=True,
                cwd=directory,
            )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
