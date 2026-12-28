#!/usr/bin/env python3
"""Tests for scripts/check-coverage.py.

The gate is the thing that decides whether the repository's Python is checked
enough, so it carries its own check: a gate that silently passes is worse than no
gate. The file name has a dash and cannot be imported as a module, so it is loaded
by path.

    python3 -m unittest discover -s scripts -p 'test_*.py'

No `if __name__ == "__main__"` guard: the gate counts this file in its total
figure, and a guard is a branch only one of whose arms can run.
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


def function(covered: int, total: int) -> dict:
    return {"summary": {"covered_lines": covered, "num_statements": total}}


def entry(statements=(10, 10), branches=(4, 4), functions=(3, 3), lines=(12, 12)) -> dict:
    """One coverage.py file entry; each measure is (covered, total)."""
    covered_statements, total_statements = statements
    covered_lines, _total_lines = lines
    covered_branches, total_branches = branches
    covered_functions, total_functions = functions
    return {
        "summary": {
            "num_statements": total_statements,
            "missing_lines": total_statements - covered_statements,
            "covered_lines": covered_lines,
            "num_branches": total_branches,
            "covered_branches": covered_branches,
        },
        "functions": {
            f"f{index}": function(1 if index < covered_functions else 0, 1)
            for index in range(total_functions)
        },
    }


def document(files: dict) -> dict:
    return {"files": files}


def complete() -> dict:
    return entry()


class Scope(unittest.TestCase):
    def test_every_tracked_python_file_is_in_scope(self):
        tracked = check_coverage.tracked_python()
        self.assertIn("scripts/check-coverage.py", tracked)
        self.assertIn("deltachat-rpc-client/src/deltachat_rpc_client/account.py", tracked)
        self.assertIn("deltachat-rpc-client/tests/conftest.py", tracked)
        self.assertFalse(any(path.endswith(".rs") for path in tracked))

    def test_source_dirs_cover_the_trees_that_hold_python(self):
        sources = check_coverage.source_dirs().split(",")
        self.assertIn("scripts", sources)
        self.assertIn("deltachat-rpc-client/src", sources)
        self.assertIn("python/src", sources)
        self.assertEqual(sources, sorted(sources))
        self.assertFalse(any(source.startswith("/") or source == "" for source in sources))

    def test_a_missing_git_says_so(self):
        saved = check_coverage.subprocess.run
        check_coverage.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 128, "", "not a repo")
        try:
            with self.assertRaises(SystemExit) as raised:
                check_coverage.tracked_python()
        finally:
            check_coverage.subprocess.run = saved
        self.assertIn("cannot list the repository's Python files", str(raised.exception))


class Paths(unittest.TestCase):
    def test_test_files(self):
        for path in [
            "scripts/test_check_coverage.py",
            "deltachat-rpc-client/tests/conftest.py",
            "deltachat-rpc-client/tests/test_calls.py",
            "python/tests/test_1_online.py",
        ]:
            self.assertTrue(check_coverage.is_test_file(path), path)

    def test_product_files(self):
        for path in [
            "scripts/check-coverage.py",
            "ci/record-contributor.py",
            "deltachat-rpc-client/src/deltachat_rpc_client/pytestplugin.py",
            "python/src/deltachat/account.py",
        ]:
            self.assertFalse(check_coverage.is_test_file(path), path)


class Measures(unittest.TestCase):
    def test_the_four_measures_are_counted_apart(self):
        measured = check_coverage.measures(
            entry(statements=(6, 9), branches=(3, 4), functions=(2, 5), lines=(11, 14))
        )
        self.assertEqual(measured["statements"], (6, 9))
        self.assertEqual(measured["branches"], (3, 4))
        self.assertEqual(measured["functions"], (2, 5))
        self.assertEqual(measured["lines"], (11, 14))

    def test_a_def_that_ran_without_its_body_is_not_a_covered_function(self):
        measured = check_coverage.measures(entry(functions=(0, 2), lines=(10, 12)))
        self.assertEqual(measured["functions"], (0, 2))

    def test_a_function_with_no_statements_is_complete(self):
        # An abstract method or a pluggy hook spec is a docstring and a
        # signature: no line in it can ever run, so there is nothing to cover.
        # The other functions in the file are still judged on their bodies.
        report = entry(functions=(1, 2))
        report["functions"]["vacuous"] = function(0, 0)
        self.assertEqual(check_coverage.measures(report)["functions"], (2, 3))

    def test_a_file_whose_only_functions_have_no_statements_is_complete(self):
        report = entry(functions=(0, 0))
        report["functions"]["vacuous"] = function(0, 0)
        self.assertEqual(check_coverage.measures(report)["functions"], (1, 1))

    def test_a_file_with_no_functions_is_complete_on_functions(self):
        self.assertEqual(check_coverage.measures(entry(functions=(0, 0)))["functions"], (0, 0))

    def test_percent(self):
        self.assertEqual(check_coverage.percent(0, 0), 100.0)
        self.assertEqual(check_coverage.percent(1, 4), 25.0)

    def test_the_figure_leaves_test_files_out(self):
        # Test code is not code to cover: the figure sums the files that are,
        # and a half-executed test module does not move it.
        files = {
            "scripts/a.py": entry(statements=(4, 8)),
            "scripts/test_a.py": entry(statements=(2, 8)),
        }
        measured = check_coverage.figures(files)
        self.assertEqual(list(measured), ["coverage"])
        self.assertEqual(measured["coverage"]["statements"], (4, 8))


class Rows(unittest.TestCase):
    def test_every_measure_is_listed(self):
        lines, short = check_coverage.rows(check_coverage.figures({"scripts/a.py": complete()}))
        self.assertEqual(len(lines), 4)
        self.assertEqual(short, [])
        self.assertIn("coverage", lines[0])
        self.assertIn("statements", lines[0])
        self.assertIn("lines", lines[3])

    def test_per_file_rows_only_name_files_below_100(self):
        files = {
            "scripts/a.py": entry(statements=(1, 2)),
            "scripts/b.py": complete(),
            "scripts/test_a.py": entry(statements=(0, 2)),
        }
        detail = check_coverage.per_file_rows(files)
        self.assertEqual(len(detail), 2)
        self.assertIn("scripts/a.py", detail[0])
        self.assertIn("statements 1/2", detail[0])


class Gate(unittest.TestCase):
    def setUp(self):
        self.saved = check_coverage.tracked_python
        check_coverage.tracked_python = lambda: ["scripts/a.py", "scripts/test_a.py"]

    def tearDown(self):
        check_coverage.tracked_python = self.saved

    def run_gate(self, content, extra=()):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fork-coverage.json"
            if content is not None:
                path.write_text(content if isinstance(content, str) else json.dumps(content))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = check_coverage.main(["check-coverage.py", str(path), *extra])
        return status, out.getvalue(), err.getvalue()

    def test_every_measure_at_100_passes(self):
        status, out, err = self.run_gate(
            document({"scripts/a.py": complete(), "scripts/test_a.py": complete()})
        )
        self.assertEqual(status, 0, err)
        self.assertIn("every measure is 100", out)

    def test_a_short_measure_fails_and_is_named(self):
        status, _, err = self.run_gate(
            document({"scripts/a.py": entry(statements=(9, 10)), "scripts/test_a.py": complete()})
        )
        self.assertEqual(status, 1)
        self.assertIn("2 of 4 measures are below 100", err)
        self.assertIn("1 of 10 uncovered", err)

    def test_a_test_file_below_100_does_not_fail(self):
        # A test module the run left half executed is not a gap in the code it
        # tests, so it does not reach the figure or the gate.
        files = {"scripts/a.py": complete(), "scripts/test_a.py": entry(branches=(1, 8))}
        status, out, err = self.run_gate(document(files))
        self.assertEqual(status, 0, err)
        self.assertIn("every measure is 100", out)

    def test_a_file_the_run_did_not_measure_fails(self):
        check_coverage.tracked_python = lambda: ["scripts/a.py", "scripts/b.py", "scripts/test_a.py"]
        status, _, err = self.run_gate(document({"scripts/a.py": complete()}))
        self.assertEqual(status, 2)
        self.assertIn("did not measure them", err)
        self.assertIn("scripts/b.py", err)
        self.assertNotIn("scripts/test_a.py", err)

    def test_a_test_file_the_run_did_not_measure_is_not_a_gap(self):
        status, out, err = self.run_gate(document({"scripts/a.py": complete()}))
        self.assertEqual(status, 0, err)

    def test_the_figure_can_be_written_for_the_run_to_record(self):
        # The gate's numbers otherwise live only in the job log, and a log is not
        # readable without a credential. This is the same figure, in a file.
        with tempfile.TemporaryDirectory() as directory:
            figure = Path(directory) / "coverage-figure.json"
            status, _, err = self.run_gate(
                document({"scripts/a.py": entry(statements=(9, 10)), "scripts/test_a.py": complete()}),
                extra=("--write-figure", str(figure)),
            )
            self.assertEqual(status, 1)
            written = json.loads(figure.read_text())
        self.assertEqual(written["files_to_cover"], 1)
        # A figure has to say which run it came from: a cancelled run records a
        # partial one, and a partial figure that looks whole is worse than none.
        self.assertIn("run_id", written)
        self.assertIn("sha", written)
        self.assertFalse(written["passed"])
        self.assertEqual(written["measures"]["statements"], {"covered": 9, "total": 10, "percent": 90.0})
        self.assertEqual(written["measures"]["branches"]["percent"], 100.0)
        self.assertEqual(written["below_100"], [
            {"path": "scripts/a.py", "measures": {"statements": {"covered": 9, "total": 10},
                                                  "lines": {"covered": 12, "total": 13}}}
        ])

    def test_the_written_figure_says_when_the_gate_passed(self):
        with tempfile.TemporaryDirectory() as directory:
            figure = Path(directory) / "coverage-figure.json"
            status, _, err = self.run_gate(
                document({"scripts/a.py": complete()}), extra=("--write-figure", str(figure))
            )
            self.assertEqual(status, 0, err)
            written = json.loads(figure.read_text())
        self.assertTrue(written["passed"])
        self.assertEqual(written["below_100"], [])

    def test_the_files_document_lists_every_file_and_marks_test_code(self):
        # The figure carries only the gated files that are short. This is the
        # whole report, so "how many files are below 100 and which" can be asked
        # of git instead of a run artifact - and it says which rows are test
        # code, because a test module below 100 is not coverage debt.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-files.json"
            status, _, err = self.run_gate(
                document({"scripts/a.py": complete(), "scripts/test_a.py": entry(branches=(1, 8))}),
                extra=("--write-files", str(path)),
            )
            self.assertEqual(status, 0, err)
            written = json.loads(path.read_text())
        self.assertEqual(written["files_total"], 2)
        self.assertEqual(written["files_below_100"], 1)
        self.assertEqual(written["files_below_100_not_test"], 0)
        self.assertIn("run_id", written)
        rows = {row["path"]: row for row in written["files"]}
        self.assertTrue(rows["scripts/test_a.py"]["is_test"])
        self.assertTrue(rows["scripts/test_a.py"]["below_100"])
        self.assertFalse(rows["scripts/a.py"]["below_100"])
        self.assertEqual(rows["scripts/a.py"]["measures"]["statements"]["percent"], 100.0)

    def test_the_files_document_names_the_files_at_zero(self):
        # A file the run never imported is at zero, and it is the row that says
        # what covering it would take. Naming it is the whole point of the file.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-files.json"
            status, _, err = self.run_gate(
                document(
                    {
                        "scripts/a.py": complete(),
                        "scripts/b.py": entry(
                            statements=(0, 10), branches=(0, 4), functions=(0, 3), lines=(0, 10)
                        ),
                    }
                ),
                extra=("--write-files", str(path)),
            )
            written = json.loads(path.read_text())
        # The document is about the report, not the gate: a file the run never
        # imported is listed even when the gate does not count it.
        self.assertEqual(written["files_at_zero"], ["scripts/b.py"])
        self.assertEqual(written["files_below_100_not_test"], 1)

    def test_a_missing_report_fails_loudly(self):
        status, _, err = self.run_gate(None)
        self.assertEqual(status, 2)
        self.assertIn("does not exist", err)

    def test_a_broken_report_fails_loudly(self):
        status, _, err = self.run_gate("{not json")
        self.assertEqual(status, 2)
        self.assertIn("not a coverage.py JSON report", err)

    def test_no_tracked_python_fails_loudly(self):
        check_coverage.tracked_python = lambda: []
        status, _, err = self.run_gate(document({}))
        self.assertEqual(status, 2)
        self.assertIn("tracks no Python", err)

    def test_listing_the_source_dirs_prints_the_coverage_argument(self):
        out = io.StringIO()
        with redirect_stdout(out):
            status = check_coverage.main(["check-coverage.py", "--list-source-dirs"])
        self.assertEqual(status, 0)
        self.assertIn("scripts", out.getvalue().strip().split(","))

    def test_listing_the_files_prints_one_per_line(self):
        out = io.StringIO()
        with redirect_stdout(out):
            status = check_coverage.main(["check-coverage.py", "--list-files"])
        self.assertEqual(status, 0)
        self.assertEqual(out.getvalue().split("\n")[:2], ["scripts/a.py", "scripts/test_a.py"])


def rust_measure(covered: int, total: int) -> dict:
    return {"count": total, "covered": covered}


def rust_path(name: str) -> str:
    return str(check_coverage.REPO / name)


def rust_entry(name: str, **measures) -> dict:
    """One llvm-cov file entry; each measure is (covered, total)."""
    return {
        "filename": rust_path(name),
        "summary": {measure: rust_measure(*value) for measure, value in measures.items()},
    }


COMPLETE_RUST = {"lines": (10, 10), "branches": (4, 4), "functions": (3, 3), "regions": (8, 8)}


def rust_document(files=None, **totals) -> dict:
    """cargo-llvm-cov's summary: one `data` entry with files and totals."""
    if not totals:
        totals = COMPLETE_RUST
    return {
        "data": [
            {
                "files": files or [],
                "totals": {measure: rust_measure(*value) for measure, value in totals.items()},
            }
        ]
    }


class RustGate(unittest.TestCase):
    """cargo-llvm-cov's summary, which the Rust coverage workflow hands the gate.

    The Rust job must fail on the figures it reports, not on a format the gate
    cannot read: a report of the wrong shape has to be named as such, and a
    figure that is short has to arrive with its number.
    """

    def run_gate(self, report):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "coverage-summary.json"
            path.write_text(json.dumps(report))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = check_coverage.main(["check-coverage.py", str(path)])
        return status, out.getvalue(), err.getvalue()

    def short_document(self, files=None, **short):
        totals = dict(COMPLETE_RUST)
        totals.update(short)
        return rust_document(files, **totals)

    def test_every_figure_at_100_passes(self):
        report = rust_document([rust_entry("src/a.rs", **COMPLETE_RUST)])
        status, out, err = self.run_gate(report)
        self.assertEqual(status, 0, err)
        self.assertIn("rust         lines", out)
        self.assertIn("rust         regions", out)
        self.assertIn("every Rust figure llvm-cov reports is 100", out)

    def test_a_short_figure_fails_and_is_named(self):
        report = self.short_document([rust_entry("src/a.rs", lines=(9, 10))], lines=(9, 10))
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 1)
        self.assertIn("1 of 4 Rust figures are below 100", err)
        self.assertIn("rust         lines", err)
        self.assertIn("1 of 10 uncovered", err)
        self.assertIn("src/a.rs", err)

    def test_a_crate_nothing_can_call_is_out_of_scope_and_named(self):
        # deltachat-ffi is the C ABI, which upstream exercises from Python; this
        # job runs no C caller, so its files are excluded with the reason rather
        # than gated at zero.
        report = self.short_document(
            [
                rust_entry("src/a.rs", **COMPLETE_RUST),
                rust_entry("deltachat-ffi/src/lib.rs", lines=(0, 10), branches=(0, 2), functions=(0, 2), regions=(0, 4)),
            ],
            lines=(10, 10),
        )
        status, out, err = self.run_gate(report)
        self.assertEqual(status, 0, err)
        self.assertIn("1 files are out of scope", out)
        self.assertIn("deltachat-ffi/", out)
        self.assertIn("the C ABI", out)

    def test_an_excluded_file_does_not_hide_a_short_one(self):
        report = self.short_document(
            [
                rust_entry("src/a.rs", lines=(9, 10), branches=(2, 2), functions=(2, 2), regions=(4, 4)),
                rust_entry("benches/b.rs", lines=(0, 10), branches=(0, 2), functions=(0, 2), regions=(0, 4)),
            ],
            lines=(9, 10),
        )
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 1)
        self.assertIn("src/a.rs", err)
        self.assertNotIn("benches/b.rs", err)

    def test_a_runner_path_keeps_its_crate(self):
        # llvm-cov writes the path it built in, which on a runner is under the
        # checkout root and not this checkout. Dropping the crate from that path
        # would silently put every crate's `src/lib.rs` in scope as `src/lib.rs`.
        self.assertEqual(
            check_coverage.rust_name("/home/runner/work/senyap/senyap/deltachat-ffi/src/lib.rs"),
            "deltachat-ffi/src/lib.rs",
        )
        self.assertIsNone(check_coverage.rust_scope("/home/runner/work/senyap/senyap/src/a.rs"))
        self.assertIsNotNone(check_coverage.rust_scope("/home/runner/work/senyap/senyap/benches/b.rs"))

    def test_a_path_from_outside_the_repository_keeps_its_name(self):
        # Nothing in it is a directory of this repository, so there is no crate
        # to keep and the file's own name is all there is.
        self.assertEqual(check_coverage.rust_name("/nowhere/x.rs"), "x.rs")

    def test_an_excluded_crate_is_excluded_through_a_runner_path(self):
        report = self.short_document(
            [
                rust_entry("/home/runner/work/senyap/senyap/src/a.rs", **COMPLETE_RUST),
                rust_entry(
                    "/home/runner/work/senyap/senyap/deltachat-jsonrpc/src/lib.rs",
                    lines=(0, 40), branches=(0, 5), functions=(0, 3), regions=(0, 8),
                ),
            ],
            lines=(10, 10),
        )
        status, out, err = self.run_gate(report)
        self.assertEqual(status, 0, err)
        self.assertIn("deltachat-jsonrpc/", out)
        self.assertNotIn("deltachat-jsonrpc/src/lib.rs", err)

    def test_the_rust_figure_is_written_with_both_numbers_named(self):
        # Two numbers that both say what they are: the gated one the gate acted
        # on, and the workspace one llvm-cov measured, which is what the history
        # and any comparison with upstream mean.
        with tempfile.TemporaryDirectory() as directory:
            figure = Path(directory) / "coverage-figure-rust.json"
            report = self.short_document(
                [
                    rust_entry("src/a.rs", lines=(9, 10), branches=(2, 2), functions=(2, 2), regions=(4, 4)),
                    # A complete file beside a short one: the figure names only
                    # the file that is short.
                    rust_entry("src/b.rs", **COMPLETE_RUST),
                    rust_entry("benches/b.rs", lines=(0, 10), branches=(0, 2), functions=(0, 2), regions=(0, 4)),
                ],
                lines=(9, 20),
            )
            with tempfile.TemporaryDirectory() as report_dir:
                path = Path(report_dir) / "coverage-summary.json"
                path.write_text(json.dumps(report))
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    status = check_coverage.main(
                        ["check-coverage.py", str(path), "--write-figure", str(figure)]
                    )
            written = json.loads(figure.read_text())
        self.assertEqual(status, 1)
        self.assertEqual(written["scope"], "rust")
        self.assertEqual(written["files_gated"], 2)
        # Two files in scope: the short one and a complete one.
        self.assertEqual(written["measures"]["lines"], {"covered": 19, "total": 20, "percent": 95.0})
        self.assertEqual(written["workspace"]["lines"], {"covered": 9, "total": 20, "percent": 45.0})
        self.assertFalse(written["passed"])
        self.assertEqual([entry["prefix"] for entry in written["out_of_scope"]], ["benches/"])
        self.assertEqual(written["below_100"], [{"path": "src/a.rs", "measures": {"lines": {"covered": 9, "total": 10}}}])

    def test_every_excluded_prefix_has_a_reason(self):
        for prefix, reason in check_coverage.RUST_OUT_OF_SCOPE.items():
            self.assertTrue(reason)
            self.assertEqual(check_coverage.rust_scope(prefix + "x.rs"), reason)
        self.assertIsNone(check_coverage.rust_scope("src/a.rs"))

    def test_the_totals_are_summed_over_the_files_in_scope(self):
        totals = check_coverage.rust_totals(
            [rust_entry("src/a.rs", lines=(1, 2)), rust_entry("src/b.rs", lines=(3, 4))]
        )
        self.assertEqual(totals["lines"], {"count": 6, "covered": 4})

    def test_a_measure_a_file_did_not_collect_is_not_summed(self):
        # llvm-cov writes a zero count for a measure it did not collect; adding
        # that in would report a total nobody measured.
        totals = check_coverage.rust_totals(
            [rust_entry("src/a.rs", lines=(1, 2)), rust_entry("src/b.rs", lines=(1, 2), regions=(0, 0))]
        )
        self.assertEqual(totals["lines"], {"count": 4, "covered": 2})
        self.assertNotIn("regions", totals)

    def test_a_measure_the_run_did_not_collect_fails(self):
        report = rust_document(lines=(10, 10), branches=(0, 0), functions=(3, 3), regions=(8, 8))
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 2)
        self.assertIn("does not measure branches", err)

    def test_a_report_with_no_data_fails(self):
        status, _, err = self.run_gate({"data": []})
        self.assertEqual(status, 2)
        self.assertIn("carries no Rust coverage data", err)

    def test_a_report_with_no_figures_fails(self):
        status, _, err = self.run_gate({"data": [{"files": [], "totals": {}}]})
        self.assertEqual(status, 2)
        self.assertIn("reports no Rust figures", err)

    def test_a_json_document_of_neither_shape_fails(self):
        status, _, err = self.run_gate({"foo": 1})
        self.assertEqual(status, 2)
        self.assertIn("not a coverage.py JSON report", err)

    def test_a_json_array_is_not_a_report(self):
        status, _, err = self.run_gate([])
        self.assertEqual(status, 2)
        self.assertIn("not a coverage.py JSON report", err)

    def test_the_files_below_100_are_capped(self):
        files = [rust_entry(f"src/f{index}.rs", lines=(0, 1)) for index in range(25)]
        report = self.short_document(files, lines=(0, 25))
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 1)
        self.assertIn("and 5 more files below 100", err)
        self.assertIn("src/f0.rs", err)

    def test_a_short_list_of_files_names_them_all(self):
        report = self.short_document([rust_entry("src/a.rs", lines=(0, 1))], lines=(0, 1))
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 1)
        self.assertNotIn("more files below 100", err)

    def test_a_file_without_a_summary_is_not_a_short_file(self):
        report = self.short_document([{"filename": rust_path("src/a.rs")}], lines=(0, 1))
        status, _, err = self.run_gate(report)
        self.assertEqual(status, 1)
        self.assertNotIn("src/a.rs", err)

    def test_a_path_outside_the_repository_keeps_its_tree(self):
        self.assertEqual(check_coverage.rust_name("/elsewhere/src/imap/a.rs"), "src/imap/a.rs")

    def test_a_path_with_no_tree_keeps_its_name(self):
        self.assertEqual(check_coverage.rust_name("/elsewhere/other/a.rs"), "a.rs")

    def test_a_path_inside_the_repository_is_relative(self):
        self.assertEqual(check_coverage.rust_name(rust_path("src/a.rs")), "src/a.rs")


class CommandLine(unittest.TestCase):
    """Run the gate the way the workflow runs it, so its exit status is tested too."""

    def run_script(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(HERE / "check-coverage.py"), *args],
            capture_output=True,
            text=True,
            cwd=cwd,
        )

    def test_listing_files_works_against_the_real_repository(self):
        result = self.run_script("--list-files")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scripts/check-coverage.py", result.stdout.split("\n"))

    def test_listing_source_dirs_works_against_the_real_repository(self):
        result = self.run_script("--list-source-dirs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scripts", result.stdout.strip().split(","))

    def test_a_missing_report_exits_two(self):
        result = self.run_script("/nonexistent/fork-coverage.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not exist", result.stderr)

    def test_running_the_file_as_a_program_exits_with_the_gate_status(self):
        argv = sys.argv
        sys.argv = ["check-coverage.py", "/nonexistent/fork-coverage.json"]
        try:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(HERE / "check-coverage.py"), run_name="__main__")
        finally:
            sys.argv = argv
        self.assertEqual(raised.exception.code, 2)

    def test_the_default_report_name_is_used_without_an_argument(self):
        result = self.run_script(cwd=str(HERE.parent))
        self.assertEqual(result.returncode, 2)
        self.assertIn("fork-coverage.json", result.stderr)
