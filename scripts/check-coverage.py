#!/usr/bin/env python3
"""Fail unless the workspace coverage is 100 on every measure, for both figures.

`cargo llvm-cov report --json --summary-only` writes one summary per measured
file and a total. The coverage workflow used to print three of those measures
and stop there. A number nothing fails on only goes down, so this gate fails the
job unless every measure is complete, and it fails it naming each figure that is
short: the failure says what to cover, not just that something is wrong.

Two figures, because they answer different questions:

* `total` - everything llvm-cov measured, test code included. Test code is
  covered by definition, so this figure flatters the workspace and on its own
  would let product coverage rot while the gate stays green.
* `product-only` - the same measures with test-only files removed. This is the
  figure that says how much of the shipped code the suite reaches.

`instructions` is llvm-cov's `regions` measure: the counters it records per
instruction range. It is printed as `regions (instructions)` so the number is
named the way the report names it rather than by a synonym.

Test-only files are recognised by path: a `tests`, `benches`, `examples` or
`fuzz` directory, or a `*_tests.rs` file. Test code inside a product file (a
`#[cfg(test)]` module at the bottom of `src/foo.rs`) cannot be separated in
llvm-cov's summary and counts in both figures. That is a limit of the report and
is stated here rather than papered over.

Usage:

    python3 scripts/check-coverage.py [coverage-summary.json]

Exit status: 0 when all eight figures are 100, 1 when any is below 100, 2 when
the report is missing, unreadable or measures nothing.
"""

import json
import sys
from pathlib import Path

MEASURES = ("lines", "branches", "functions", "regions")
LABELS = {
    "lines": "lines",
    "branches": "branches",
    "functions": "functions",
    "regions": "regions (instructions)",
}
FIGURES = ("total", "product-only")
TEST_DIRS = {"tests", "benches", "examples", "fuzz"}

DEFAULT_REPORT = "coverage-summary.json"


def is_test_file(filename: str) -> bool:
    """Whether a measured path is test-only code rather than shipped code."""
    parts = Path(filename).parts
    if any(part in TEST_DIRS for part in parts[:-1]):
        return True
    name = parts[-1] if parts else filename
    return name == "tests.rs" or name.endswith("_tests.rs")


def summarise(files: list[dict]) -> dict[str, tuple[int, int]]:
    """Sum covered and total counts per measure over the given files."""
    totals = {measure: [0, 0] for measure in MEASURES}
    for entry in files:
        summary = entry["summary"]
        for measure in MEASURES:
            if measure not in summary:
                raise KeyError(f"{entry['filename']}: no '{measure}' in its summary")
            totals[measure][0] += summary[measure]["covered"]
            totals[measure][1] += summary[measure]["count"]
    return {measure: (covered, count) for measure, (covered, count) in totals.items()}


def percent(covered: int, count: int) -> float:
    return 100.0 if count == 0 else covered * 100 / count


def figures(files: list[dict]) -> dict[str, dict[str, tuple[int, int]]]:
    """The two figures, each as measure -> (covered, count)."""
    return {
        "total": summarise(files),
        "product-only": summarise([f for f in files if not is_test_file(f["filename"])]),
    }


def report(
    measured: dict[str, dict[str, tuple[int, int]]]
) -> tuple[list[str], list[tuple[str, str, float, int, int]]]:
    """The eight rows of the table, and the rows that are below 100."""
    rows = []
    short = []
    for figure in FIGURES:
        for measure in MEASURES:
            covered, count = measured[figure][measure]
            value = percent(covered, count)
            rows.append(
                f"  {figure:<12} {LABELS[measure]:<22} {value:7.2f}%  {covered}/{count}"
            )
            if covered != count:
                short.append((figure, measure, value, covered, count))
    return rows, short


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else DEFAULT_REPORT)
    if not path.exists():
        print(
            f"coverage gate: {path} does not exist, so there is no coverage to gate",
            file=sys.stderr,
        )
        return 2
    try:
        document = json.loads(path.read_text())
        files = document["data"][0]["files"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
        print(f"coverage gate: {path} is not an llvm-cov summary: {error}", file=sys.stderr)
        return 2
    if not files:
        print(f"coverage gate: {path} measures no files", file=sys.stderr)
        return 2

    try:
        measured = figures(files)
    except KeyError as error:
        print(f"coverage gate: {error.args[0]}", file=sys.stderr)
        return 2

    rows, short = report(measured)
    print(f"coverage gate: {len(files)} measured files, {path}")
    print("\n".join(rows))
    print()

    if not short:
        print("coverage gate: all eight figures are 100")
        return 0

    print(f"coverage gate: {len(short)} of 8 figures are below 100", file=sys.stderr)
    for figure, measure, value, covered, count in short:
        print(
            f"  {figure:<12} {LABELS[measure]:<22} {value:7.2f}%  "
            f"{count - covered} of {count} uncovered",
            file=sys.stderr,
        )
    print(
        "\nEvery figure must be 100: the total and the product-only figure, on "
        "lines, branches, functions and regions (instructions). Cover the code, "
        "or delete it when it is dead; do not lower the gate.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
