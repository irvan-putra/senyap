#!/usr/bin/env python3
"""Write the suites' results where they can be read without the log.

The suites step runs one pytest per module, and until now everything it learned
went into the job log. The job log is not readable without a credential: on
2026-12-27 `GET /actions/jobs/<id>/logs` answered 403 for this public
repository, and the run page said "exit code 1" and nothing about which tests
failed or how long each module took.

So each module writes a JUnit XML, and this script turns the set of them into one
point in `suite-results.json`, in the repository, keyed on the run id:

    {"started": "2026-12-27",
     "runs": [{"run_id": "52031564114", "run_at": "2026-12-27T00:28:30Z",
               "sha": "b84a033", "relay_delay_ms": 0,
               "totals": {"tests": 237, "passed": 203, "failed": 19,
                          "errors": 15, "skipped": 9, "time": 2100.3},
               "modules": [{"module": "python/tests/test_1_online.py",
                            "result": "FAILED", "tests": 4, "passed": 2,
                            "failed": 1, "errors": 1, "skipped": 0,
                            "time": 320.5}],
               "failures": [{"module": "python/tests/test_1_online.py",
                             "test": "python/tests/test_1_online.py::test_x",
                             "outcome": "failed", "time": 120.03,
                             "timed_out": true,
                             "message": "Failed: Timeout >120.0s"}]}]}

A test that hit `--timeout=120` is marked, because "slow because the relay is
slow" and "wrong" are different problems, and the record should say which one a
failure is without anyone opening a log.

    python3 scripts/summarize_suites.py "$RUNNER_TEMP/junit" \
        --history suite-results.json

One point per run, keyed on the run id, so a re-run replaces its point instead of
duplicating it. The run id and time come from GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT
in Actions and from --run-id and --now outside it, the same way
`tools/coverage_point.py` records coverage.
"""
import argparse
import datetime
import json
import os
import re
import sys
import xml.etree.ElementTree as ElementTree

DEFAULT_HISTORY = "suite-results.json"

# pytest-timeout writes "Failed: Timeout >120.0s" when it stops a test, and some
# code paths say "timed out"; either is the mark of a test that ran out of time
# rather than one that asserted something false.
TIMED_OUT = re.compile(r"timeout\s*>\s*[\d.]+s|timed out", re.I)

# Enough of a message to tell one failure from another, including the line that
# names the exception: a failure whose message is the first frame of a traceback
# says nothing about why it failed, which is what 200 characters gave when
# execnet raised inside a released core.
MESSAGE_CHARS = 600


def message_of(element):
    """What went wrong, from a failure, error or skip.

    The message attribute is usually the assertion; the element's text is the
    traceback, whose last line names the exception. Both are worth keeping: the
    first says where, the second says what, and a record with only the first is
    a record that cannot be acted on.
    """
    lines = [line.strip() for line in (element.text or "").splitlines() if line.strip()]
    message = (element.get("message") or "").strip()
    if not message and lines:
        message = lines[0]
    if lines and lines[-1] != message:
        message = "%s ... %s" % (message, lines[-1])
    return message.strip()[:MESSAGE_CHARS]


def outcome_of(case):
    """(outcome, message) for one test case: error, failed, skipped or passed."""
    for child in case:
        if child.tag in ("failure", "error"):
            return ("failed" if child.tag == "failure" else "error"), message_of(child)
        if child.tag == "skipped":
            return "skipped", message_of(child)
    return "passed", ""


def test_id(module, classname, name):
    """The id pytest would print: file::name, with the class when there is one."""
    parts = classname.split(".") if classname else []
    tail = parts[-1] if parts else ""
    if tail[:1].isupper():
        return "%s::%s::%s" % (module, tail, name)
    return "%s::%s" % (module, name)


def read_report(path):
    """The cases in one JUnit XML and the module's own wall clock.

    Returns (cases, seconds, error). A file that does not parse comes back as an
    error rather than raising: one broken report should not cost the record of
    every other module.
    """
    try:
        root = ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        return [], None, "unparseable: %s" % error
    seconds = None
    for suite in root.iter("testsuite"):
        if suite.get("time"):
            seconds = float(suite.get("time"))
            break
    stem = os.path.basename(path)[: -len(".xml")] if path.endswith(".xml") else os.path.basename(path)
    cases = []
    for case in root.iter("testcase"):
        outcome, message = outcome_of(case)
        module = case.get("file") or stem
        cases.append(
            {
                "module": module,
                "test": test_id(module, case.get("classname"), case.get("name") or ""),
                "outcome": outcome,
                "time": float(case.get("time") or 0.0),
                "timed_out": bool(TIMED_OUT.search(message)),
                "message": message,
            }
        )
    return cases, seconds, None


def summarize(directory):
    """The modules and failures of a directory of JUnit reports."""
    modules, failures, notes = [], [], []
    names = sorted(name for name in os.listdir(directory) if name.endswith(".xml"))
    if not names:
        notes.append("no JUnit reports in %s, so no suite result was recorded" % directory)
    for name in names:
        cases, seconds, error = read_report(os.path.join(directory, name))
        if error:
            notes.append("%s: %s" % (name, error))
            continue
        counts = {"tests": len(cases), "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
        for case in cases:
            key = {"passed": "passed", "failed": "failed", "error": "errors", "skipped": "skipped"}
            counts[key[case["outcome"]]] += 1
            if case["outcome"] in ("failed", "error"):
                failures.append(case)
        module = cases[0]["module"] if cases else name[: -len(".xml")]
        modules.append(
            dict(
                module=module,
                result="FAILED" if counts["failed"] or counts["errors"] else "passed",
                time=seconds if seconds is not None else round(sum(c["time"] for c in cases), 2),
                **counts
            )
        )
    totals = {
        "tests": sum(m["tests"] for m in modules),
        "passed": sum(m["passed"] for m in modules),
        "failed": sum(m["failed"] for m in modules),
        "errors": sum(m["errors"] for m in modules),
        "skipped": sum(m["skipped"] for m in modules),
        "time": round(sum(m["time"] for m in modules), 2),
    }
    return modules, failures, totals, notes


def load(path):
    if not os.path.exists(path):
        return {"started": datetime.date.today().isoformat(), "runs": []}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc.setdefault("runs", [])
    doc.setdefault("started", datetime.date.today().isoformat())
    return doc


def append(doc, point):
    """True when the point was added, False when that run is already recorded."""
    key = str(point.get("run_id"))
    for index, existing in enumerate(doc["runs"]):
        if str(existing.get("run_id")) == key:
            doc["runs"][index] = point
            doc["runs"].sort(key=lambda p: p.get("run_at") or "")
            return False
    doc["runs"].append(point)
    doc["runs"].sort(key=lambda p: p.get("run_at") or "")
    return True


def report(modules, failures, totals):
    """The lines a reader sees in the log, so the log and the record agree."""
    lines = []
    for module in modules:
        lines.append(
            "  %-58s %-6s %4d tests  %5.1fs" % (module["module"], module["result"], module["tests"], module["time"])
        )
    for failure in failures:
        mark = " (timed out)" if failure["timed_out"] else ""
        lines.append("  FAILED %s%s: %s" % (failure["test"], mark, failure["message"]))
    lines.append(
        "  %d tests, %d passed, %d failed, %d errors, %d skipped, %.1fs"
        % (totals["tests"], totals["passed"], totals["failed"], totals["errors"], totals["skipped"], totals["time"])
    )
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description="record this run's suite results in this repository")
    parser.add_argument("reports", help="directory of JUnit XML reports, one per module")
    parser.add_argument("--history", default=DEFAULT_HISTORY)
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
    parser.add_argument("--sha", default=os.environ.get("GITHUB_SHA"))
    parser.add_argument("--delay-ms", default=os.environ.get("FAKE_RELAY_DELAY_MS") or "0")
    parser.add_argument("--now", default=None)
    args = parser.parse_args(argv)

    if not os.path.isdir(args.reports):
        print("summarize_suites: %s is not a directory, so nothing was recorded" % args.reports, file=sys.stderr)
        return 2
    run_id = args.run_id
    if not run_id:
        print(
            "summarize_suites: no run id (set GITHUB_RUN_ID or --run-id), so a re-run "
            "could not be told from the first run",
            file=sys.stderr,
        )
        return 2
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT")
    if attempt and attempt != "1":
        run_id = "%s.%s" % (run_id, attempt)
    now = args.now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    modules, failures, totals, notes = summarize(args.reports)
    point = dict(
        run_id=run_id,
        run_at=now,
        sha=(args.sha or "")[:7],
        relay_delay_ms=int(args.delay_ms),
        totals=totals,
        modules=modules,
        failures=failures,
    )
    if notes:
        point["notes"] = notes
    doc = load(args.history)
    added = append(doc, point)
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    for line in report(modules, failures, totals):
        print(line)
    for note in notes:
        print("summarize_suites: %s" % note, file=sys.stderr)
    print("summarize_suites: %s run %s in %s" % ("recorded" if added else "replaced", run_id, args.history))
    return 0


if __name__ == "__main__":
    sys.exit(main())
