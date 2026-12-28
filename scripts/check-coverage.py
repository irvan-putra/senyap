#!/usr/bin/env python3
"""Fail unless the Python in this repository is 100 on every measure, both figures.

What is gated. Every Python file the repository tracks, upstream's included: the
JSON-RPC client the fork ships is Delta Chat's code, and it is measured by the
fork's own test, which drives it through a fake relay instead of a real one. A
file that no test can reach is a gap to report, not a file to leave out, so the
gate fails when a tracked file was not measured at all as well as when it is
short.

The Rust workspace is read from a different report. `coverage.py` cannot see
Rust, so the `Rust coverage` workflow hands this script cargo-llvm-cov's summary
instead, and it names each figure llvm-cov reports there: lines, branches,
functions and regions. There is one figure on that side, not two, because
upstream's Rust tests sit inside the files they test and no split can separate
them; and a measure the report did not collect is a failure rather than a
figure that is absent from the list, since its coverage is then unknown.

The four measures are the ones the other repositories gate on: statements,
branches, functions and lines. `coverage.py` reports all four per file, so none
of them is a synonym for another: a statement can span several lines and a line
can hold several statements, a function counts as covered when any of its body
ran (a `def` line that executed but whose body never ran is not covered), and
branches are the arcs the tracer took. A function with no statements at all - an
abstract method, a pluggy hook specification - has no body that could run, so it
is complete by definition rather than a gap.

One figure, over every tracked file that is not a test file: the code that has
to be covered. Test code is not in it, which is what the other forks' runners do
as well - jacoco measures main sources, jest instruments what the tests load,
Go's profile leaves `_test.go` out, and bayang's c8 excludes its test directory
by name. A test file that is counted as code to cover measures the tests
themselves, and upstream's test modules can only be "covered" by writing tests
for tests.

The gate fails when any figure is below 100 and names each figure, each file and
each measure that is short, so the failure says what to write rather than only
that the job is red.

Usage:

    # The files the coverage run has to measure, one path per line.
    python3 scripts/check-coverage.py --list-files

    # The gate itself.
    python3 scripts/check-coverage.py [fork-coverage.json]

Exit status: 0 when every figure is 100, 1 when any is below 100, 2 when the
report is missing, unreadable, of neither shape, or does not measure a file the
repository tracks.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MEASURES = ("statements", "branches", "functions", "lines")
LABELS = {
    "statements": "statements",
    "branches": "branches",
    "functions": "functions",
    "lines": "lines",
}
FIGURES = ("coverage",)
RUST_MEASURES = ("lines", "branches", "functions", "regions")
RUST_FILE_ROWS = 20
DEFAULT_REPORT = "fork-coverage.json"
TEST_NAMES = ("conftest.py",)


def tracked_python() -> list[str]:
    """Every Python file git tracks in this repository, relative to its root."""
    result = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z", "*.py"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(f"cannot list the repository's Python files: {result.stderr.strip()}")
    return sorted(path for path in result.stdout.split("\0") if path)


def source_dirs() -> str:
    """The `coverage --source` argument that reaches every tracked Python file.

    `coverage.py` reports a file it never imported as 0% only when the file sits
    under a directory named in `--source`, and that directory has to be where the
    module is importable from: naming a top-level tree misses a `src/` layout,
    which is how both Python packages here are laid out. So each file's package
    root is walked up from its own directory, and the roots are what is passed.
    They are derived from what git tracks, so a new tree of Python is measured the
    day it lands instead of being silently absent from the report.
    """
    roots = set()
    for path in tracked_python():
        root = (REPO / path).parent
        while (root / "__init__.py").is_file():
            root = root.parent
        roots.add(str(root.relative_to(REPO)))
    return ",".join(sorted(roots))


def is_test_file(path: str) -> bool:
    """Whether a path is test code rather than shipped code."""
    parts = Path(path).parts
    if any(part in ("tests", "test") for part in parts[:-1]):
        return True
    return parts[-1].startswith("test_") or parts[-1] in TEST_NAMES


def measures(entry: dict) -> dict[str, tuple[int, int]]:
    """The four measures of one coverage.py file entry, as (covered, total)."""
    summary = entry["summary"]
    statements = summary["num_statements"] - summary["missing_lines"]
    lines = summary["covered_lines"]
    # A function is covered when any line of its body ran. A function with no
    # statements at all has no body that could run: an abstract method or a
    # pluggy hook specification is a docstring and a signature, and the body
    # belongs to whatever implements it. Counting those as uncovered asks for a
    # test of nothing, so they are complete by definition, the same way a file
    # with no functions is complete on the functions measure.
    functions = sum(
        1
        for function in entry.get("functions", {}).values()
        if function["summary"]["num_statements"] == 0 or function["summary"]["covered_lines"] > 0
    )
    return {
        "statements": (statements, summary["num_statements"]),
        "branches": (summary["covered_branches"], summary["num_branches"]),
        "functions": (functions, len(entry.get("functions", {}))),
        "lines": (lines, lines + summary["missing_lines"]),
    }


def figure(entries: list[dict]) -> dict[str, tuple[int, int]]:
    """The four measures summed over the given file entries."""
    totals = {measure: [0, 0] for measure in MEASURES}
    for entry in entries:
        for measure, (covered, total) in measures(entry).items():
            totals[measure][0] += covered
            totals[measure][1] += total
    return {measure: (covered, total) for measure, (covered, total) in totals.items()}


def percent(covered: int, total: int) -> float:
    return 100.0 if total == 0 else covered * 100 / total


def figures(files: dict[str, dict]) -> dict[str, dict[str, tuple[int, int]]]:
    """The one figure: measure -> (covered, total) over the files that must be covered."""
    covered = {path: entry for path, entry in files.items() if not is_test_file(path)}
    return {"coverage": figure(list(covered.values()))}


def figure_document(measured_files: dict[str, dict], measured: dict, short: list) -> dict:
    """The figure as a document, for the run to record.

    The gate's numbers live in its output, and the output of a job is a log,
    which cannot be read without a credential. This is the same figure written
    where the repository can hold it: the four measures over the files that must
    be covered, and which files are short.
    """
    totals = {}
    for measure, (covered, total) in measured["coverage"].items():
        totals[measure] = {
            "covered": covered,
            "total": total,
            "percent": round(percent(covered, total), 2),
        }
    files = []
    for path in sorted(measured_files):
        below = {
            measure: {"covered": covered, "total": total}
            for measure, (covered, total) in measures(measured_files[path]).items()
            if covered != total
        }
        if below:
            files.append({"path": path, "measures": below})
    return {
        # Which run this figure came from: a figure without it cannot be told
        # from one a cancelled run recorded half way through the suites.
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "sha": os.environ.get("GITHUB_SHA", "")[:7],
        "files_to_cover": len(measured_files),
        "measures": totals,
        "below_100": files,
        "passed": not short,
    }


def files_document(files: dict[str, dict]) -> dict:
    """Every file in the report, with its measures and whether it is test code.

    The figure carries only the files that must be covered, and of those only the
    ones short of 100. That leaves "how many files are below 100, which are they,
    and why" unanswerable from the repository: the answer includes the test files
    the gate excludes and the files no test imported at all, and neither appears
    in the figure. This is the whole report, so the question can be asked of git
    instead of a run artifact - and it says which rows are test code, because a
    test module below 100 is not coverage debt.
    """
    rows = []
    for path in sorted(files):
        measured = measures(files[path])
        rows.append(
            {
                "path": path,
                "is_test": is_test_file(path),
                "below_100": any(covered != total for covered, total in measured.values()),
                "measures": {
                    name: {
                        "covered": covered,
                        "total": total,
                        "percent": round(percent(covered, total), 2),
                    }
                    for name, (covered, total) in measured.items()
                },
            }
        )
    return {
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "sha": os.environ.get("GITHUB_SHA", "")[:7],
        "files_total": len(rows),
        "files_below_100": sum(1 for row in rows if row["below_100"]),
        "files_below_100_not_test": sum(1 for row in rows if row["below_100"] and not row["is_test"]),
        "files_at_zero": [
            row["path"]
            for row in rows
            if row["measures"]["lines"]["total"] and not row["measures"]["lines"]["covered"]
        ],
        "files": rows,
    }


def rows(measured: dict[str, dict[str, tuple[int, int]]]) -> tuple[list[str], list[tuple]]:
    """One row per measure, and the rows that are below 100."""
    lines = []
    short = []
    for name in FIGURES:
        for measure in MEASURES:
            covered, total = measured[name][measure]
            value = percent(covered, total)
            lines.append(f"  {name:<12} {LABELS[measure]:<12} {value:7.2f}%  {covered}/{total}")
            if covered != total:
                short.append((name, measure, value, covered, total))
    return lines, short


def per_file_rows(files: dict[str, dict]) -> list[str]:
    """One row per file that is below 100 on some measure."""
    lines = []
    for path in sorted(files):
        measured = measures(files[path])
        if all(covered == total for covered, total in measured.values()):
            continue
        parts = "  ".join(
            f"{LABELS[measure]} {covered}/{total}" for measure, (covered, total) in measured.items()
        )
        lines.append(f"  {path:<52} {parts}")
    return lines


def is_rust_report(report: object) -> bool:
    """Whether a parsed report is cargo-llvm-cov's summary rather than coverage.py's."""
    return isinstance(report, dict) and "data" in report


# Rust that nothing in this job can call, with the reason each is out of scope.
# The fork changes no Rust - the divergence table has no `.rs` row and
# `check-divergences.py` fails on any changed path without one - so this is
# upstream's code measured by upstream's own tests, and these are the parts those
# tests cannot reach here.
RUST_OUT_OF_SCOPE = {
    "deltachat-ffi/": "the C ABI: upstream exercises it from Python, and this job runs no C caller",
    "deltachat-jsonrpc/": "the JSON-RPC server: upstream's tests for it are the Python ones this fork disables, because they configure real accounts on chatmail's relay",
    "deltachat-repl/": "a REPL binary: nothing in this run starts it",
    "deltachat-rpc-server/": "the server binary: nothing in this run starts it",
    "benches/": "criterion benchmarks: never run in a test job",
    "fuzz/": "fuzz targets: never run in a test job",
}


def rust_scope(filename: str) -> str | None:
    """The reason a Rust file is out of scope, or None when it is measured."""
    name = rust_name(filename)
    for prefix, reason in RUST_OUT_OF_SCOPE.items():
        if name.startswith(prefix):
            return reason
    return None


def rust_totals(files: list[dict]) -> dict:
    """The sum of the per-file summaries, so the gate can gate a subset.

    llvm-cov's own `totals` block covers every file it saw, which includes the
    crates nothing here can call; summing the files that are in scope is what
    makes the excluded ones actually excluded rather than only reported.
    """
    totals: dict[str, dict] = {}
    for entry in files:
        for measure, part in (entry.get("summary") or {}).items():
            if not part.get("count"):
                continue
            running = totals.setdefault(measure, {"count": 0, "covered": 0})
            running["count"] += part["count"]
            running["covered"] += part["covered"]
    return totals


def rust_measures(summary: dict) -> dict[str, tuple[int, int]]:
    """The measures one llvm-cov summary block reports, as (covered, total).

    A measure with no entries is left out: llvm-cov writes a zero count for a
    measure the run did not collect, and a measure nobody collected is not a
    figure that is short, it is one whose coverage is unknown.
    """
    measured = {}
    for measure in RUST_MEASURES:
        part = summary.get(measure) or {}
        if part.get("count"):
            measured[measure] = (part["covered"], part["count"])
    return measured


def rust_rows(totals: dict) -> tuple[list[str], list[tuple]]:
    """The Rust table rows, and the figures below 100."""
    lines = []
    short = []
    for measure, (covered, total) in rust_measures(totals).items():
        value = percent(covered, total)
        lines.append(f"  rust         {measure:<12} {value:7.2f}%  {covered}/{total}")
        if covered != total:
            short.append((measure, value, covered, total))
    return lines, short


def rust_name(filename: str) -> str:
    """A Rust file's path from the repository root.

    llvm-cov writes the path it built in, which is the checkout root on a runner
    and the same repository here. When it is a path this checkout cannot place,
    the part from `src` is kept, because two Rust files named `session.rs` in
    different trees are not the same file to whoever reads the failure.
    """
    path = Path(filename)
    if not path.is_absolute():
        # Already relative to the repository root, and the crate is part of the
        # name: `deltachat-ffi/src/lib.rs` and `deltachat-jsonrpc/src/lib.rs` are
        # two files, not one.
        return str(path)
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        # The checkout root on a runner is not this checkout, so find the first
        # component that is a directory of this repository and keep the path from
        # there. Keeping only the part from `src` would drop the crate, and the
        # crate is what tells `deltachat-ffi/src/lib.rs` from
        # `deltachat-jsonrpc/src/lib.rs` - and what the scope list matches on.
        parts = path.parts[1:] if path.anchor else path.parts
        for index, part in enumerate(parts):
            if (REPO / part).is_dir():
                return "/".join(parts[index:])
        return path.name


def rust_file_rows(files: list[dict]) -> list[str]:
    """The Rust files below 100, lowest coverage first, capped so the log stays readable."""
    short = []
    for entry in files:
        measured = rust_measures(entry.get("summary") or {})
        if not any(covered != total for covered, total in measured.values()):
            continue
        lowest = min(percent(covered, total) for covered, total in measured.values())
        parts = "  ".join(f"{measure} {covered}/{total}" for measure, (covered, total) in measured.items())
        short.append((lowest, f"  {rust_name(entry.get('filename', '?')):<52} {parts}"))
    short.sort(key=lambda row: row[0])
    rows = [row for _, row in short[:RUST_FILE_ROWS]]
    if len(short) > RUST_FILE_ROWS:
        rows.append(f"  ... and {len(short) - RUST_FILE_ROWS} more files below 100")
    return rows


def rust_figure_document(files: list[dict], out_of_scope: list[dict], gated: dict, workspace: dict, short: list) -> dict:
    """The Rust figure as a document: the gated one, and the workspace's beside it.

    Two numbers, each saying what it is. The gated figure is the one the gate
    acts on, so it is the one a gate column should show; the workspace figure is
    every file llvm-cov instrumented, which is what the history and any
    comparison with upstream's own numbers mean.
    """
    def measures_of(block):
        return {
            measure: {"covered": covered, "total": total, "percent": round(percent(covered, total), 2)}
            for measure, (covered, total) in rust_measures(block).items()
        }

    excluded = []
    for prefix, reason in RUST_OUT_OF_SCOPE.items():
        count = sum(1 for entry in out_of_scope if rust_scope(entry.get("filename", "")) == reason)
        if count:
            excluded.append({"prefix": prefix, "files": count, "reason": reason})
    below = []
    for entry in files:
        measured = rust_measures(entry.get("summary") or {})
        short_measures = {
            measure: {"covered": covered, "total": total}
            for measure, (covered, total) in measured.items()
            if covered != total
        }
        if short_measures:
            below.append({"path": rust_name(entry.get("filename", "?")), "measures": short_measures})
    return {
        "scope": "rust",
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "sha": os.environ.get("GITHUB_SHA", "")[:7],
        "files_gated": len(files),
        "measures": measures_of(gated),
        "workspace": measures_of(workspace),
        "out_of_scope": excluded,
        "below_100": below,
        "passed": not short,
    }


def gate_rust(report: dict, path: Path, write_figure: str | None = None) -> int:
    """Gate cargo-llvm-cov's summary, naming each Rust figure it reports."""
    data = report["data"]
    if not data:
        print(f"fork coverage gate: {path} carries no Rust coverage data", file=sys.stderr)
        return 2
    files = data[0].get("files") or []
    out_of_scope = [entry for entry in files if rust_scope(entry.get("filename", ""))]
    files = [entry for entry in files if not rust_scope(entry.get("filename", ""))]
    # The totals are summed over the files in scope rather than taken from
    # llvm-cov's own block, which counts the excluded crates too.
    workspace_totals = data[0].get("totals") or {}
    totals = rust_totals(files) if out_of_scope else workspace_totals
    measured = rust_measures(totals)
    lines, short = rust_rows(totals)
    if write_figure:
        Path(write_figure).write_text(
            json.dumps(rust_figure_document(files, out_of_scope, totals, workspace_totals, short), indent=1) + "\n"
        )
    if not lines:
        print(f"fork coverage gate: {path} reports no Rust figures", file=sys.stderr)
        return 2

    print(f"fork coverage gate: {len(files)} Rust files, {path}")
    if out_of_scope:
        print(
            f"fork coverage gate: {len(out_of_scope)} files are out of scope, because nothing "
            "in this job can call them:"
        )
        for prefix, reason in RUST_OUT_OF_SCOPE.items():
            count = sum(1 for entry in out_of_scope if rust_scope(entry.get("filename", "")) == reason)
            if count:
                print(f"  {prefix:<24} {count:>3} files  {reason}")
    print("\n".join(lines))
    absent = [measure for measure in RUST_MEASURES if measure not in measured]
    if absent:
        print(
            "fork coverage gate: the report does not measure "
            f"{', '.join(absent)}, so their coverage is unknown. Run llvm-cov with "
            "`--branch` so every figure is collected:",
            file=sys.stderr,
        )
        return 2

    if not short:
        print("fork coverage gate: every Rust figure llvm-cov reports is 100")
        return 0

    print(
        f"fork coverage gate: {len(short)} of {len(measured)} Rust figures are below 100",
        file=sys.stderr,
    )
    for measure, value, covered, total in short:
        print(
            f"  rust         {measure:<12} {value:7.2f}%  {total - covered} of {total} uncovered",
            file=sys.stderr,
        )
    print("\nRust files below 100:", file=sys.stderr)
    print("\n".join(rust_file_rows(files)), file=sys.stderr)
    print(
        "\nEvery figure must be 100. Cover the code, or delete it when it is dead; do not "
        "lower the gate.",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", nargs="?", default=DEFAULT_REPORT)
    parser.add_argument(
        "--list-files",
        action="store_true",
        help="print the files the run has to measure, one per line, and exit",
    )
    parser.add_argument(
        "--write-figure",
        metavar="PATH",
        help="also write the figure as JSON to PATH, so the run can record it "
        "where it can be read without the job log",
    )
    parser.add_argument(
        "--write-files",
        metavar="PATH",
        help="also write every file in the report, with its measures and whether "
        "it is test code, as JSON to PATH. The figure says which files must be "
        "covered and which are short; this says what the whole report holds, so "
        "a question about the files the gate does not count can be answered from "
        "the repository instead of a run artifact",
    )
    parser.add_argument(
        "--list-source-dirs",
        action="store_true",
        help="print the comma-separated `coverage --source` argument and exit",
    )
    args = parser.parse_args(argv[1:])

    if args.list_source_dirs:
        print(source_dirs())
        return 0

    tracked = tracked_python()
    if args.list_files:
        print("\n".join(tracked))
        return 0

    if not tracked:
        print("fork coverage gate: the repository tracks no Python", file=sys.stderr)
        return 2

    path = Path(args.report)
    if not path.exists():
        print(
            f"fork coverage gate: {path} does not exist, so there is no coverage to gate",
            file=sys.stderr,
        )
        return 2
    try:
        report = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        print(f"fork coverage gate: {path} is not a coverage.py JSON report: {error}", file=sys.stderr)
        return 2
    if is_rust_report(report):
        return gate_rust(report, path, args.write_figure)
    try:
        files = report["files"]
    except (KeyError, TypeError) as error:
        print(f"fork coverage gate: {path} is not a coverage.py JSON report: {error}", file=sys.stderr)
        return 2

    # Written before the gate decides anything: a run that fails is the one whose
    # list matters most, and a partial report still says which files it holds.
    if args.write_files:
        Path(args.write_files).write_text(json.dumps(files_document(files), indent=1) + "\n")

    # Test files are not code to cover, so a test module the run did not measure
    # is not a gap. Everything else must be in the report.
    unmeasured = [name for name in tracked if not is_test_file(name) and name not in files]
    if unmeasured:
        print(
            "fork coverage gate: these files are tracked but the run did not measure them, "
            "so their coverage is unknown. A file no test reaches is a gap to report, not a "
            "file to leave out:",
            file=sys.stderr,
        )
        for name in unmeasured:
            print(f"  {name}", file=sys.stderr)
        print(
            "Measure them: run the tests under `coverage run --source=.` from the repository root.",
            file=sys.stderr,
        )
        return 2

    measured_files = {name: files[name] for name in tracked if not is_test_file(name)}
    measured = figures(measured_files)
    lines, short = rows(measured)
    if args.write_figure:
        Path(args.write_figure).write_text(
            json.dumps(figure_document(measured_files, measured, short), indent=1) + "\n"
        )
    print(f"fork coverage gate: {len(measured_files)} files to cover, {path}")
    print("\n".join(lines))
    print()

    if not short:
        print("fork coverage gate: every measure is 100")
        return 0

    print(f"fork coverage gate: {len(short)} of {len(MEASURES)} measures are below 100", file=sys.stderr)
    for name, measure, value, covered, total in short:
        print(
            f"  {name:<12} {LABELS[measure]:<12} {value:7.2f}%  {total - covered} of {total} uncovered",
            file=sys.stderr,
        )
    detail = per_file_rows(measured_files)
    print("\nFiles below 100:", file=sys.stderr)
    print("\n".join(detail), file=sys.stderr)
    print(
        "\nEvery measure must be 100 on every tracked file that is not a test file: "
        "statements, branches, functions and lines. Cover the code, or delete it when it is "
        "dead; do not lower the gate.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
