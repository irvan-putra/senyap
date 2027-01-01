"""Offline tests for tools/coverage_point.py.

The script writes one coverage point per run into this repository's history file,
which another repository reads with no credential, so a wrong point is worse than
no point: it is the record other people act on. Everything here runs against
throwaway files and a fixed clock.
"""

import contextlib
import io
import json
import os
import pathlib
import runpy
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))

import coverage_point  # noqa: E402

JACOCO = """\
<report name="x">
<counter type="INSTRUCTION" missed="10" covered="90"/>
<counter type="BRANCH" missed="5" covered="5"/>
<counter type="METHOD" missed="1" covered="9"/>
<counter type="LINE" missed="20" covered="80"/>
</report>
"""

LCOV = """\
TN:
SF:src/a.rs
LF:100
LH:75
BRF:10
BRH:5
FNF:4
FNH:3
end_of_record
"""

ISTANBUL = {
    "total": {
        "statements": {"covered": 9, "total": 10},
        "branches": {"covered": 1, "total": 2},
        "functions": {"covered": 3, "total": 3},
        "lines": {"covered": 8, "total": 10},
    }
}


class Jacoco(unittest.TestCase):
    def test_the_last_counter_of_each_kind_is_the_one_reported(self):
        twice = JACOCO + JACOCO.replace('missed="10" covered="90"', 'missed="1" covered="99"')
        counts = coverage_point.parse_jacoco(twice)
        self.assertEqual(counts["statements"], 99.0)
        self.assertEqual(counts["statements_covered"], 99)
        self.assertEqual(counts["statements_total"], 100)

    def test_a_kind_with_no_counter_has_no_percentage(self):
        counts = coverage_point.parse_jacoco('<counter type="LINE" missed="1" covered="1"/>')
        self.assertEqual(counts["lines"], 50.0)
        self.assertIsNone(counts["branches"])

    def test_no_counters_at_all_reports_no_measure(self):
        counts = coverage_point.parse_jacoco("<report/>")
        self.assertEqual(set(counts.values()), {None})


class Lcov(unittest.TestCase):
    def test_every_record_is_summed_not_only_the_last(self):
        # lcov writes LH/LF once per file, and reading only the last one recorded
        # one file's coverage as the whole run's: the Rust history said 165 of 173
        # lines while the workspace has tens of thousands.
        counts = coverage_point.parse_lcov(LCOV + LCOV.replace("LH:75", "LH:80"))
        self.assertEqual(counts["lines_covered"], 155)
        self.assertEqual(counts["lines_total"], 200)
        self.assertEqual(counts["lines"], 77.5)

    def test_statements_follow_lines(self):
        counts = coverage_point.parse_lcov(LCOV)
        self.assertEqual(counts["statements"], counts["lines"])
        self.assertEqual(counts["statements_total"], counts["lines_total"])

    def test_a_record_without_counters_reports_nothing(self):
        counts = coverage_point.parse_lcov("TN:\nSF:a.rs\nend_of_record\n")
        self.assertIsNone(counts["lines"])
        self.assertNotIn("lines_covered", counts)


class Istanbul(unittest.TestCase):
    def test_the_four_measures_are_read(self):
        counts = coverage_point.parse_istanbul(ISTANBUL)
        self.assertEqual(counts["statements"], 90.0)
        self.assertEqual(counts["branches"], 50.0)
        self.assertEqual(counts["lines_covered"], 8)

    def test_a_document_without_a_total_reports_no_measure(self):
        self.assertEqual(set(coverage_point.parse_istanbul({}).values()), {None})

    def test_a_measure_that_is_not_counted_is_skipped(self):
        counts = coverage_point.parse_istanbul(
            {"total": {"lines": {"covered": "8", "total": 10}, "statements": {"covered": 1, "total": 1}}}
        )
        self.assertEqual(counts["statements"], 100.0)
        self.assertIsNone(counts["lines"])

    def test_a_document_of_nothing_reports_no_measure(self):
        self.assertEqual(set(coverage_point.parse_istanbul(None).values()), {None})


class Percentages(unittest.TestCase):
    def test_a_zero_total_has_no_percentage(self):
        counts = coverage_point._with_percentages({"lines": 0, "lines_total": 0})
        self.assertIsNone(counts["lines"])

    def test_a_measure_without_a_count_has_no_percentage(self):
        counts = coverage_point._with_percentages({"lines": 1})
        self.assertIsNone(counts["lines"])

    def test_a_complete_measure_has_both(self):
        counts = coverage_point._with_percentages({"lines": 1, "lines_total": 4})
        self.assertEqual(counts["lines"], 25.0)
        self.assertEqual(counts["lines_covered"], 1)


class History(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.directory.name) / "coverage-history.json"

    def tearDown(self):
        self.directory.cleanup()

    def test_a_missing_file_starts_an_empty_history(self):
        document = coverage_point.load(str(self.path))
        self.assertEqual(document["points"], [])
        self.assertTrue(document["started"])

    def test_an_existing_file_keeps_its_points(self):
        self.path.write_text(json.dumps({"started": "2026-01-01", "points": [{"run_id": "1"}]}))
        document = coverage_point.load(str(self.path))
        self.assertEqual(document["started"], "2026-01-01")
        self.assertEqual(len(document["points"]), 1)

    def test_a_file_without_the_keys_gets_them(self):
        self.path.write_text(json.dumps({}))
        document = coverage_point.load(str(self.path))
        self.assertEqual(document["points"], [])
        self.assertTrue(document["started"])

    def test_a_new_point_is_added(self):
        document = {"points": []}
        added, why = coverage_point.append(
            document, {"run_id": "7", "run_at": "2026-01-02"}
        )
        self.assertTrue(added)
        self.assertEqual(why, "")
        self.assertEqual(len(document["points"]), 1)

    def test_a_run_that_is_already_recorded_is_not_added_twice(self):
        document = {"points": [{"run_id": 7, "run_at": "2026-01-02"}]}
        added, why = coverage_point.append(document, {"run_id": "7"})
        self.assertFalse(added)
        self.assertEqual(why, "this run is already recorded")
        self.assertEqual(len(document["points"]), 1)

    def test_points_are_kept_in_time_order(self):
        document = {"points": [{"run_id": "1", "run_at": "2026-01-03"}]}
        coverage_point.append(document, {"run_id": "2", "run_at": "2026-01-01"})
        coverage_point.append(document, {"run_id": "3"})
        self.assertEqual([point["run_id"] for point in document["points"]], ["3", "2", "1"])


class Main(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.history = self.root / "coverage-history.json"

    def tearDown(self):
        self.directory.cleanup()

    def run_main(self, *args, env=None):
        # Both keys are always cleared, not only when a test passes env: a re-run
        # of the workflow exports GITHUB_RUN_ATTEMPT=2 to every test in this file,
        # and a test that named its own run id got the attempt appended and went
        # red on the second attempt of a run - which is why the suite passed for
        # as long as every run was a first attempt.
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with mock.patch.dict(os.environ, env or {}, clear=False):
                for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
                    os.environ.pop(key, None)
                os.environ.update(env or {})
                status = coverage_point.main(["--history", str(self.history), *args])
        return status, out.getvalue(), err.getvalue()

    def test_an_ambient_attempt_does_not_reach_a_test_that_passes_no_env(self):
        # The guard for the helper itself: this file runs under attempt 2 whenever
        # the workflow is re-run, and that attempt used to reach every test below.
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}, clear=False):
            status, out, _ = self.run_main(
                "--lcov", self.write("lcov.info", LCOV), "--run-id", "11", "--now", "2026-01-01T00:00:00Z"
            )
        self.assertEqual(status, 0)
        self.assertIn("recorded run 11 ", out)
        self.assertEqual(json.loads(self.history.read_text())["points"][0]["run_id"], "11")

    def test_an_explicit_run_id_still_carries_an_ambient_attempt(self):
        # The rule the helper above isolates: the attempt is part of the key, so a
        # re-run is a second point rather than a silent replacement of the first.
        # Called without the helper's clearing so the ambient attempt is the input.
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}, clear=False):
                status = coverage_point.main(
                    ["--history", str(self.history), "--lcov", self.write("lcov.info", LCOV),
                     "--run-id", "11", "--now", "2026-01-01T00:00:00Z"]
                )
        self.assertEqual(status, 0)
        self.assertIn("recorded run 11.2", out.getvalue())
        self.assertEqual(json.loads(self.history.read_text())["points"][0]["run_id"], "11.2")

    def write(self, name, text):
        path = self.root / name
        path.write_text(text)
        return str(path)

    def test_a_jacoco_report_is_recorded(self):
        status, out, _ = self.run_main(
            "--jacoco", self.write("jacoco.xml", JACOCO), "--run-id", "11", "--now", "2026-01-01T00:00:00Z"
        )
        self.assertEqual(status, 0)
        self.assertIn("recorded run 11", out)
        document = json.loads(self.history.read_text())
        self.assertEqual(document["points"][0]["run_id"], "11")
        self.assertEqual(document["points"][0]["statements"], 90.0)

    def test_an_lcov_report_is_recorded(self):
        status, _, _ = self.run_main("--lcov", self.write("lcov.info", LCOV), "--run-id", "12")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(self.history.read_text())["points"][0]["lines"], 75.0)

    def test_an_istanbul_report_is_recorded(self):
        status, _, _ = self.run_main("--istanbul", self.write("s.json", json.dumps(ISTANBUL)), "--run-id", "13")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(self.history.read_text())["points"][0]["functions"], 100.0)

    def test_the_run_id_comes_from_the_environment_in_actions(self):
        status, out, _ = self.run_main(
            "--lcov", self.write("lcov.info", LCOV), env={"GITHUB_RUN_ID": "99", "GITHUB_RUN_ATTEMPT": "1"}
        )
        self.assertEqual(status, 0)
        self.assertIn("run 99", out)

    def test_a_retry_carries_its_attempt(self):
        status, out, _ = self.run_main(
            "--lcov", self.write("lcov.info", LCOV), env={"GITHUB_RUN_ID": "99", "GITHUB_RUN_ATTEMPT": "2"}
        )
        self.assertEqual(status, 0)
        self.assertIn("run 99.2", out)

    def test_no_source_is_refused(self):
        status, _, err = self.run_main("--run-id", "1")
        self.assertEqual(status, 2)
        self.assertIn("name one of", err)

    def test_a_report_with_no_counters_records_nothing(self):
        status, _, err = self.run_main("--jacoco", self.write("jacoco.xml", "<report/>"), "--run-id", "1")
        self.assertEqual(status, 1)
        self.assertIn("no counters found", err)

    def test_no_run_id_is_refused(self):
        status, _, err = self.run_main("--lcov", self.write("lcov.info", LCOV), env={})
        self.assertEqual(status, 2)
        self.assertIn("no run id", err)

    def test_the_second_run_of_the_same_job_is_reported_as_already_recorded(self):
        self.run_main("--lcov", self.write("lcov.info", LCOV), "--run-id", "5")
        status, out, _ = self.run_main("--lcov", self.write("lcov.info", LCOV), "--run-id", "5")
        self.assertEqual(status, 0)
        self.assertIn("already recorded", out)

    def test_running_as_a_program_exits_with_the_script_status(self):
        argv = sys.argv
        sys.argv = ["coverage_point.py", "--history", str(self.history), "--run-id", "1"]
        try:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(HERE.parent / "tools" / "coverage_point.py"), run_name="__main__")
        finally:
            sys.argv = argv
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
