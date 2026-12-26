#!/usr/bin/env python3
"""Fail unless the Python in this repository is 100 on every measure, both figures.

What is gated. Every Python file the repository tracks, upstream's included: the
JSON-RPC client the fork ships is Delta Chat's code, and it is measured by the
fork's own test, which drives it through a fake relay instead of a real one. A
file that no test can reach is a gap to report, not a file to leave out, so the
gate fails when a tracked file was not measured at all as well as when it is
short.

The Rust library is not measured here. It is upstream's and its coverage is
reported by the coverage workflow without a threshold; `coverage.py` cannot see
Rust in any case.

The four measures are the ones the other repositories gate on: statements,
branches, functions and lines. `coverage.py` reports all four per file, so none
of them is a synonym for another: a statement can span several lines and a line
can hold several statements, a function counts as covered when any of its body
ran (a `def` line that executed but whose body never ran is not covered), and
branches are the arcs the tracer took.

Two figures, because they answer different questions:

* `total` - every tracked file, the tests included. Test code is covered by
  definition, so this figure alone would stay green while the code it tests
  rotted.
* `product-only` - the same measures with the test files removed.

The gate fails when any figure is below 100 and names each figure, each file and
each measure that is short, so the failure says what to write rather than only
that the job is red.

Usage:

    # The files the coverage run has to measure, one path per line.
    python3 scripts/check-coverage.py --list-files

    # The gate itself.
    python3 scripts/check-coverage.py [fork-coverage.json]

Exit status: 0 when all eight figures are 100, 1 when any is below 100, 2 when
the report is missing, unreadable, or does not measure a file the repository
tracks.
"""

import argparse
import json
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
FIGURES = ("total", "product-only")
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
    functions = sum(
        1 for function in entry.get("functions", {}).values() if function["summary"]["covered_lines"] > 0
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
    """Both figures, each as measure -> (covered, total)."""
    product = {path: entry for path, entry in files.items() if not is_test_file(path)}
    return {
        "total": figure(list(files.values())),
        "product-only": figure(list(product.values())),
    }


def rows(measured: dict[str, dict[str, tuple[int, int]]]) -> tuple[list[str], list[tuple]]:
    """The eight table rows, and the rows that are below 100."""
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


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", nargs="?", default=DEFAULT_REPORT)
    parser.add_argument(
        "--list-files",
        action="store_true",
        help="print the files the run has to measure, one per line, and exit",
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
        files = json.loads(path.read_text())["files"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        print(f"fork coverage gate: {path} is not a coverage.py JSON report: {error}", file=sys.stderr)
        return 2

    unmeasured = [name for name in tracked if name not in files]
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

    measured_files = {name: files[name] for name in tracked}
    measured = figures(measured_files)
    lines, short = rows(measured)
    print(f"fork coverage gate: {len(measured_files)} tracked files, {path}")
    print("\n".join(lines))
    print()

    if not short:
        print("fork coverage gate: all eight figures are 100")
        return 0

    print(f"fork coverage gate: {len(short)} of 8 figures are below 100", file=sys.stderr)
    for name, measure, value, covered, total in short:
        print(
            f"  {name:<12} {LABELS[measure]:<12} {value:7.2f}%  {total - covered} of {total} uncovered",
            file=sys.stderr,
        )
    detail = per_file_rows(measured_files)
    print("\nFiles below 100:", file=sys.stderr)
    print("\n".join(detail), file=sys.stderr)
    print(
        "\nEvery figure must be 100: the total and the product-only figure, on statements, "
        "branches, functions and lines. Cover the code, or delete it when it is dead; do not "
        "lower the gate.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
