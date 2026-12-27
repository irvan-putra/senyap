"""Tests for scripts/summarize_suites.py, the suite-results record.

The script exists because the job log is not readable without a credential, so
what it writes is the only account of a red run: these tests pin the shape of
that account, and every branch in the script, because the gate asks for all of
them.
"""
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import summarize_suites


def case(name, time="0.5", file="deltachat-rpc-client/tests/test_x.py", classname="deltachat_rpc_client.tests.test_x", child=None):
    """One <testcase>, with an optional failure, error or skip child."""
    attrs = 'name="%s" time="%s" classname="%s"' % (name, time, classname)
    if file:
        attrs += ' file="%s"' % file
    if child is None:
        return "<testcase %s/>" % attrs
    return "<testcase %s>%s</testcase>" % (attrs, child)


def report(*cases, time="12.5"):
    """A whole JUnit XML document, as pytest writes one."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<testsuites><testsuite name="pytest" errors="0" failures="0" skipped="0" tests="%d" time="%s">'
        "%s</testsuite></testsuites>" % (len(cases), time, "".join(cases))
    )


class Outcome(unittest.TestCase):
    def test_a_failure_carries_its_message(self):
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring(
            '<testcase><failure message="Failed: Timeout &gt;120.0s">traceback</failure></testcase>'
        )
        # The traceback's last line rides along with the message: a record that
        # kept only the first line could not say why a test failed.
        self.assertEqual(
            summarize_suites.outcome_of(element), ("failed", "Failed: Timeout >120.0s ... traceback")
        )

    def test_an_error_without_a_message_attribute_uses_the_first_line_and_the_last(self):
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring("<testcase><error>\nModuleNotFoundError: no execnet\nmore\n</error></testcase>")
        self.assertEqual(
            summarize_suites.outcome_of(element), ("error", "ModuleNotFoundError: no execnet ... more")
        )

    def test_a_skip_is_reported_as_a_skip(self):
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring('<testcase><skipped message="needs iroh"/></testcase>')
        self.assertEqual(summarize_suites.outcome_of(element), ("skipped", "needs iroh"))

    def test_a_child_that_is_not_an_outcome_is_not_one(self):
        # pytest writes <system-out> and friends inside a case; they say nothing
        # about whether it passed.
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring("<testcase><system-out>noise</system-out></testcase>")
        self.assertEqual(summarize_suites.outcome_of(element), ("passed", ""))

    def test_a_case_with_no_child_passed(self):
        import xml.etree.ElementTree as ElementTree

        self.assertEqual(summarize_suites.outcome_of(ElementTree.fromstring("<testcase/>")), ("passed", ""))

    def test_the_exception_line_is_kept_beside_the_message(self):
        # execnet raised inside a released core and the record kept only the
        # first frame of the traceback, which said nothing about why. The last
        # line is the exception, and it goes with the message.
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring(
            "<failure message=\"RemoteError: Traceback (most recent call last)\">"
            "Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: no relay on 443"
            "</failure>"
        )
        message = summarize_suites.message_of(element)
        self.assertIn("RemoteError", message)
        self.assertIn("ValueError: no relay on 443", message)

    def test_a_message_with_nothing_in_it_is_empty(self):
        import xml.etree.ElementTree as ElementTree

        self.assertEqual(summarize_suites.message_of(ElementTree.fromstring("<failure></failure>")), "")

    def test_a_long_message_is_cut_to_one_readable_line(self):
        import xml.etree.ElementTree as ElementTree

        element = ElementTree.fromstring('<failure message="%s"></failure>' % ("x" * 800))
        self.assertEqual(len(summarize_suites.message_of(element)), summarize_suites.MESSAGE_CHARS)


class Ids(unittest.TestCase):
    def test_a_plain_test_is_file_and_name(self):
        self.assertEqual(
            summarize_suites.test_id("python/tests/test_3_offline.py", "python.tests.test_3_offline", "test_save_draft"),
            "python/tests/test_3_offline.py::test_save_draft",
        )

    def test_a_class_test_keeps_its_class(self):
        self.assertEqual(
            summarize_suites.test_id("python/tests/test_1_online.py", "python.tests.test_1_online.TestOnlineConfigureFails", "test_invalid_user"),
            "python/tests/test_1_online.py::TestOnlineConfigureFails::test_invalid_user",
        )

    def test_no_classname_at_all_is_file_and_name(self):
        self.assertEqual(summarize_suites.test_id("a.py", None, "test_x"), "a.py::test_x")


class Reports(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def write(self, name, content):
        path = os.path.join(self.directory.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def test_a_passing_module_is_summarized(self):
        self.write("a.xml", report(case("test_one"), case("test_two")))
        modules, failures, totals, notes = summarize_suites.summarize(self.directory.name)
        self.assertEqual(notes, [])
        self.assertEqual(failures, [])
        self.assertEqual(modules[0]["result"], "passed")
        self.assertEqual(modules[0]["tests"], 2)
        self.assertEqual(modules[0]["time"], 12.5)
        self.assertEqual(totals["passed"], 2)

    def test_a_failing_module_is_named_with_its_failure(self):
        self.write("a.xml", report(case("test_one", child='<failure message="assert 2 == 1"/>'), case("test_two")))
        modules, failures, totals, notes = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules[0]["result"], "FAILED")
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["message"], "assert 2 == 1")
        self.assertFalse(failures[0]["timed_out"])
        self.assertEqual(totals["failed"], 1)

    def test_a_timeout_is_marked_as_one(self):
        self.write("a.xml", report(case("test_slow", time="120.0", child='<failure message="Failed: Timeout &gt;120.0s"/>')))
        _, failures, _, _ = summarize_suites.summarize(self.directory.name)
        self.assertTrue(failures[0]["timed_out"])

    def test_a_case_without_a_file_attribute_falls_back_to_the_report_name(self):
        self.write("test_fallback.py.xml", report(case("test_one", file=None)))
        modules, _, _, _ = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules[0]["module"], "test_fallback.py")

    def test_a_report_with_no_cases_takes_its_name_from_the_file(self):
        self.write("test_empty.py.xml", report())
        modules, failures, totals, _ = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules[0]["module"], "test_empty.py")
        self.assertEqual(modules[0]["tests"], 0)
        self.assertEqual(failures, [])
        self.assertEqual(totals["tests"], 0)

    def test_a_report_without_a_suite_time_uses_the_sum_of_its_tests(self):
        self.write("a.xml", report(case("test_one", time="2.0"), case("test_two", time="3.0"), time=""))
        modules, _, _, _ = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules[0]["time"], 5.0)

    def test_a_broken_report_is_a_note_and_not_a_crash(self):
        self.write("broken.xml", "<testsuites><testsuite")
        modules, _, _, notes = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("unparseable", notes[0])

    def test_an_empty_directory_is_a_note(self):
        modules, failures, totals, notes = summarize_suites.summarize(self.directory.name)
        self.assertEqual(modules, [])
        self.assertEqual(failures, [])
        self.assertEqual(totals["tests"], 0)
        self.assertIn("no JUnit reports", notes[0])


class History(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.history = os.path.join(self.directory.name, "suite-results.json")

    def point(self, run_id, run_at="2026-12-27T00:28:30Z"):
        return dict(run_id=run_id, run_at=run_at)

    def test_a_new_run_is_appended(self):
        doc = summarize_suites.load(self.history)
        self.assertTrue(summarize_suites.append(doc, self.point("1")))
        self.assertTrue(summarize_suites.append(doc, self.point("2", "2026-12-27T01:00:00Z")))
        self.assertEqual([p["run_id"] for p in doc["runs"]], ["1", "2"])

    def test_a_re_run_replaces_its_own_point(self):
        doc = summarize_suites.load(self.history)
        summarize_suites.append(doc, self.point("1"))
        self.assertFalse(summarize_suites.append(doc, dict(self.point("1"), relay_delay_ms=200)))
        self.assertEqual(len(doc["runs"]), 1)
        self.assertEqual(doc["runs"][0]["relay_delay_ms"], 200)

    def test_an_existing_history_is_read_back(self):
        with open(self.history, "w", encoding="utf-8") as f:
            json.dump({"started": "2026-12-26", "runs": [self.point("9", "2026-12-26T00:00:00Z")]}, f)
        doc = summarize_suites.load(self.history)
        self.assertEqual([p["run_id"] for p in doc["runs"]], ["9"])

    def test_a_missing_history_starts_one(self):
        doc = summarize_suites.load(self.history)
        self.assertEqual(doc["runs"], [])
        self.assertIn("started", doc)


class Main(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.reports = os.path.join(self.directory.name, "junit")
        os.mkdir(self.reports)
        self.history = os.path.join(self.directory.name, "suite-results.json")
        # A re-run of the workflow exports GITHUB_RUN_ATTEMPT=2 to every test here,
        # and the recorder appends it to whatever run id it is given, so a test that
        # named its own run id recorded "52031564114.2" and failed on a second
        # attempt and nowhere else - the same leak tests/test_coverage_point.py had.
        for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
            previous = os.environ.pop(key, None)
            if previous is not None:
                self.addCleanup(os.environ.__setitem__, key, previous)

    def run_main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = summarize_suites.main([self.reports, "--history", self.history, *extra])
        return status, out.getvalue(), err.getvalue()

    def test_a_run_is_recorded_with_its_delay_and_sha(self):
        with open(os.path.join(self.reports, "a.xml"), "w", encoding="utf-8") as f:
            f.write(report(case("test_one"), case("test_two", child='<failure message="assert 2 == 1"/>')))
        status, out, err = self.run_main("--run-id", "52031564114", "--sha", "b84a033586cfb79aa8a772a4fb66981437318cb1", "--delay-ms", "0")
        self.assertEqual(status, 0, err)
        with open(self.history, encoding="utf-8") as f:
            point = json.load(f)["runs"][0]
        self.assertEqual(point["run_id"], "52031564114")
        self.assertEqual(point["sha"], "b84a033")
        self.assertEqual(point["relay_delay_ms"], 0)
        self.assertEqual(point["totals"]["failed"], 1)
        self.assertEqual(len(point["failures"]), 1)
        self.assertIn("2 tests, 1 passed, 1 failed", out)
        self.assertIn("FAILED deltachat-rpc-client/tests/test_x.py::test_two", out)

    def test_an_ambient_attempt_is_recorded_as_its_own_point(self):
        """The rule the setUp above isolates: the attempt is part of the key, so a
        re-run is a second point rather than a silent replacement of the first."""
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.addCleanup(os.environ.pop, "GITHUB_RUN_ATTEMPT", None)
        status, _, err = self.run_main("--run-id", "52031564114", "--delay-ms", "0")
        self.assertEqual(status, 0, err)
        with open(self.history, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["runs"][0]["run_id"], "52031564114.2")

    def test_the_delay_is_recorded_as_a_number(self):
        status, _, err = self.run_main("--run-id", "1", "--delay-ms", "200")
        self.assertEqual(status, 0, err)
        with open(self.history, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["runs"][0]["relay_delay_ms"], 200)

    def test_a_missing_reports_directory_is_a_failure(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = summarize_suites.main([os.path.join(self.directory.name, "absent"), "--history", self.history])
        self.assertEqual(status, 2)
        self.assertIn("is not a directory", err.getvalue())

    def test_no_run_id_is_a_failure(self):
        saved = os.environ.pop("GITHUB_RUN_ID", None)
        self.addCleanup(lambda: os.environ.__setitem__("GITHUB_RUN_ID", saved) if saved else None)
        status, _, err = self.run_main()
        self.assertEqual(status, 2)
        self.assertIn("no run id", err)

    def test_a_second_attempt_gets_its_own_point(self):
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.addCleanup(os.environ.pop, "GITHUB_RUN_ATTEMPT")
        status, _, err = self.run_main("--run-id", "77")
        self.assertEqual(status, 0, err)
        with open(self.history, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["runs"][0]["run_id"], "77.2")

    def test_the_notes_reach_the_log(self):
        with open(os.path.join(self.reports, "broken.xml"), "w", encoding="utf-8") as f:
            f.write("<testsuites>")
        status, _, err = self.run_main("--run-id", "1", "--now", "2026-12-27T00:00:00Z")
        self.assertEqual(status, 0, err)
        self.assertIn("summarize_suites: broken.xml: unparseable", err)
        with open(self.history, encoding="utf-8") as f:
            self.assertIn("notes", json.load(f)["runs"][0])


    def test_running_the_file_as_a_program_exits_with_its_status(self):
        argv = sys.argv
        sys.argv = ["summarize_suites.py", os.path.join(self.directory.name, "absent"), "--history", self.history]
        try:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "summarize_suites.py"), run_name="__main__")
        finally:
            sys.argv = argv
        self.assertEqual(raised.exception.code, 2)
