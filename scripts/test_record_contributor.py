"""Offline tests for ci/record-contributor.py."""

import base64
import importlib.util
import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "ci" / "record-contributor.py"
spec = importlib.util.spec_from_file_location("record_contributor", SCRIPT)
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)

MAINTAINERS = """\
This file lists the maintainer.

M: Irvan Putra <irvan.putra@example.org>
"""

CONTRIBUTORS = """\
This file records contributors.

N: Someone Else
E: someone@example.net
D: author of a push
"""


class Token(unittest.TestCase):
    def test_missing_token_exits(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False):
            with self.assertRaises(SystemExit):
                recorder.token()

    def test_token_is_stripped(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "  abc  "}, clear=False):
            self.assertEqual(recorder.token(), "abc")


class Addresses(unittest.TestCase):
    def test_maintainer_field(self):
        self.assertEqual(
            recorder.addresses_in("M: Irvan <A@B.org>\nM: X <c@d.org>\nnot a line", "M"),
            {"a@b.org", "c@d.org"},
        )

    def test_contributor_field(self):
        self.assertEqual(
            recorder.addresses_in("E: a@b.org\nN: name\nE:  c@d.org ", "E"),
            {"a@b.org", "c@d.org"},
        )

    def test_empty_text(self):
        self.assertEqual(recorder.addresses_in("", "M"), set())
        self.assertEqual(recorder.addresses_in(None, "E"), set())

    def test_maintainers_in_keeps_the_name(self):
        self.assertEqual(
            recorder.maintainers_in("M: Irvan Putra <A@B.org>"), [("Irvan Putra", "a@b.org")]
        )


class Edits(unittest.TestCase):
    def test_identical(self):
        self.assertEqual(recorder.edits("abc", "abc"), 0)

    def test_empty_sides(self):
        self.assertEqual(recorder.edits("", "abc"), 3)
        self.assertEqual(recorder.edits("abc", ""), 3)

    def test_single_edit(self):
        self.assertEqual(recorder.edits("irvan.putra", "irvan.putr"), 1)

    def test_two_edits(self):
        self.assertEqual(recorder.edits("abc", "axc"), 1)
        self.assertEqual(recorder.edits("abcd", "axcy"), 2)


class Names(unittest.TestCase):
    def test_normalised_name(self):
        self.assertEqual(recorder.normalised_name("Irvan_Putra "), "irvan putra")
        self.assertEqual(recorder.normalised_name("irvan-putra"), "irvan putra")
        self.assertEqual(recorder.normalised_name(None), "")

    def test_plain_local(self):
        self.assertEqual(recorder.plain_local("irvan.putra+tag"), "irvanputra")


class MaintainerShaped(unittest.TestCase):
    maintainers = [("Irvan Putra", "irvan.putra@example.org")]

    def check(self, email, name=""):
        return recorder.maintainer_shaped(email, name, self.maintainers)

    def test_own_address(self):
        self.assertEqual(
            self.check("IRVAN.PUTRA@example.org"), "the maintainer's own address"
        )

    def test_one_edit_away(self):
        self.assertIn("one or two edits", self.check("irvan.putr@example.org"))

    def test_dots_or_tag_changed(self):
        self.assertIn(
            "dots or a tag", self.check("irvanputra+x@example.org")
        )

    def test_own_noreply_address(self):
        self.assertEqual(
            self.check("123+irvan-putra@users.noreply.github.com"),
            "the maintainer's own GitHub noreply address",
        )

    def test_own_name(self):
        self.assertEqual(self.check("other@example.net", "IRVAN PUTRA"), "the maintainer's own name")

    def test_another_noreply_address(self):
        self.assertIsNone(
            self.check("999+someone-else@users.noreply.github.com", "Someone Else")
        )

    def test_other_person(self):
        self.assertIsNone(self.check("someone@example.net", "Someone Else"))

    def test_empty_identity(self):
        self.assertIsNone(self.check("", ""))


class BotAndInvented(unittest.TestCase):
    def test_bot_shapes(self):
        self.assertTrue(recorder.bot("x", "dependabot[bot]@users.noreply.github.com"))
        self.assertTrue(recorder.bot("Some [bot]", "x@example.org"))
        self.assertTrue(recorder.bot("GitHub", "noreply@github.com"))
        self.assertTrue(recorder.bot("Actions", "actions@github.com"))
        self.assertFalse(recorder.bot("Someone", "someone@example.org"))

    def test_invented_domains(self):
        for email in (
            "a@instinct.com",
            "a@sub.instinct.com",
            "a@instinct.local",
            "a@vanipy.com",
        ):
            self.assertIsNotNone(recorder.invented(email), email)

    def test_undeliverable_domains(self):
        self.assertIn("cannot receive mail", recorder.invented("a@localhost"))
        self.assertIn("cannot receive mail", recorder.invented("a@host.local"))

    def test_noreply_without_number(self):
        self.assertIn(
            "no account number", recorder.invented("someone@users.noreply.github.com")
        )

    def test_no_domain(self):
        self.assertIn("no domain", recorder.invented("someone"))

    def test_real_address_is_allowed(self):
        self.assertIsNone(recorder.invented("someone@example.org"))
        self.assertIsNone(recorder.invented("123+someone@users.noreply.github.com"))


class NewEntries(unittest.TestCase):
    allowed = {"someone@example.net"}
    maintainers = [("Irvan Putra", "irvan.putra@example.org")]

    def test_new_author_is_collected(self):
        commits = [{"author": {"name": "New Person", "email": "new@example.org"}}]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {"new@example.org": "New Person"})
        self.assertEqual(refused, [])

    def test_pull_request_shape(self):
        commits = [
            {"commit": {"author": {"name": "New Person", "email": "new@example.org"}}}
        ]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {"new@example.org": "New Person"})

    def test_recorded_and_bot_authors_are_skipped(self):
        commits = [
            {"author": {"name": "Someone", "email": "someone@example.net"}},
            {"author": {"name": "bot", "email": "noreply@github.com"}},
            {"author": {"name": "No Address", "email": ""}},
        ]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual((new, refused), ({}, []))

    def test_committer_is_ignored(self):
        commits = [
            {
                "author": {"name": "New Person", "email": "new@example.org"},
                "committer": {"name": "Agent", "email": "agent@instinct.com"},
            }
        ]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {"new@example.org": "New Person"})
        self.assertEqual(refused, [])

    def test_maintainer_shaped_author_is_refused(self):
        commits = [
            {"author": {"name": "Irvan", "email": "irvan.putr@example.org"}},
        ]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {})
        self.assertEqual(len(refused), 1)
        self.assertIn("one or two edits", refused[0][1])

    def test_invented_author_is_refused(self):
        commits = [{"author": {"name": "Agent", "email": "agent@instinct.com"}}]
        new, refused = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {})
        self.assertEqual(len(refused), 1)

    def test_name_defaults_to_address(self):
        commits = [{"author": {"email": "new@example.org"}}]
        new, _ = recorder.new_entries(commits, self.allowed, self.maintainers)
        self.assertEqual(new, {"new@example.org": "new@example.org"})


class PushedBranch(unittest.TestCase):
    def test_default_branch_push(self):
        self.assertEqual(
            recorder.pushed_branch({"ref": "refs/heads/main"}, "main"), "main"
        )

    def test_pull_request_event_is_refused(self):
        with self.assertRaises(recorder.Refused):
            recorder.pushed_branch({"pull_request": {"number": 1}}, "main")

    def test_tag_push_is_refused(self):
        with self.assertRaises(recorder.Refused):
            recorder.pushed_branch({"ref": "refs/tags/v1"}, "main")

    def test_other_branch_is_refused(self):
        with self.assertRaises(recorder.Refused):
            recorder.pushed_branch({"ref": "refs/heads/side"}, "main")

    def test_missing_default_branch_is_refused(self):
        with self.assertRaises(recorder.Refused):
            recorder.pushed_branch({"ref": "refs/heads/main"}, "")


class ReadFile(unittest.TestCase):
    def test_decodes_base64(self):
        with mock.patch.object(
            recorder,
            "call",
            return_value={
                "encoding": "base64",
                "content": base64.b64encode(b"hello").decode(),
                "sha": "abc",
            },
        ):
            self.assertEqual(recorder.read_file("o/r", "F"), ("hello", "abc"))

    def test_unreadable_shapes_return_none(self):
        with mock.patch.object(recorder, "call", return_value={"encoding": "utf-8"}):
            self.assertEqual(recorder.read_file("o/r", "F"), (None, None))
        with mock.patch.object(recorder, "call", side_effect=SystemExit):
            self.assertEqual(recorder.read_file("o/r", "F"), (None, None))


class Main(unittest.TestCase):
    def run_main(self, event, files, calls, environ):
        def fake_call(method, path, body=None, accept="application/vnd.github+json"):
            calls.append((method, path, body))
            if method == "GET" and path.endswith("/repos/o/r"):
                return {"default_branch": "main"}
            if method == "GET" and path.endswith(recorder.MAINTAINERS):
                return {
                    "encoding": "base64",
                    "content": base64.b64encode(files[recorder.MAINTAINERS].encode()).decode(),
                    "sha": "m-sha",
                }
            if method == "GET" and path.endswith(recorder.CONTRIBUTORS):
                return {
                    "encoding": "base64",
                    "content": base64.b64encode(files[recorder.CONTRIBUTORS].encode()).decode(),
                    "sha": "c-sha",
                }
            return {}

        with tempfile.TemporaryDirectory() as tmp:
            event_path = pathlib.Path(tmp) / "event.json"
            event_path.write_text(json.dumps(event))
            env = dict(environ, GITHUB_EVENT_PATH=str(event_path))
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(
                recorder, "call", side_effect=fake_call
            ):
                return recorder.main()

    def test_records_a_new_author(self):
        event = {
            "ref": "refs/heads/main",
            "commits": [
                {
                    "author": {"name": "New Person", "email": "new@example.org"},
                    "timestamp": "2026-12-26T01:00:00Z",
                }
            ],
        }
        calls = []
        code = self.run_main(
            event,
            {recorder.MAINTAINERS: MAINTAINERS, recorder.CONTRIBUTORS: CONTRIBUTORS},
            calls,
            {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"},
        )
        self.assertEqual(code, 0)
        put = [c for c in calls if c[0] == "PUT"]
        self.assertEqual(len(put), 1)
        body = base64.b64decode(put[0][2]["content"]).decode()
        self.assertIn("E: new@example.org", body)
        self.assertIn("D: author of a push to main on 2026-12-26", body)
        self.assertEqual(put[0][2]["sha"], "c-sha")
        self.assertIn("New Person", put[0][2]["message"])

    def test_nothing_to_record(self):
        event = {"ref": "refs/heads/main", "commits": []}
        calls = []
        code = self.run_main(
            event,
            {recorder.MAINTAINERS: MAINTAINERS, recorder.CONTRIBUTORS: CONTRIBUTORS},
            calls,
            {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"},
        )
        self.assertEqual(code, 0)
        self.assertEqual([c for c in calls if c[0] == "PUT"], [])

    def test_refused_author_exits(self):
        event = {
            "ref": "refs/heads/main",
            "commits": [{"author": {"name": "Agent", "email": "agent@instinct.com"}}],
        }
        calls = []
        with self.assertRaises(SystemExit):
            self.run_main(
                event,
                {recorder.MAINTAINERS: MAINTAINERS, recorder.CONTRIBUTORS: CONTRIBUTORS},
                calls,
                {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"},
            )
        self.assertEqual([c for c in calls if c[0] == "PUT"], [])

    def test_missing_repository_exits(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": ""}, clear=False):
            with self.assertRaises(SystemExit):
                recorder.main()

    def test_missing_event_file_exits(self):
        with mock.patch.dict(
            os.environ,
            {"GITHUB_REPOSITORY": "o/r", "GITHUB_EVENT_PATH": "/nonexistent/event.json"},
            clear=False,
        ):
            with self.assertRaises(SystemExit):
                recorder.main()


class Call(unittest.TestCase):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return self.payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def test_successful_call_parses_json(self):
        with mock.patch.object(recorder.urllib.request, "urlopen", return_value=self.Response(b'{"ok": true}')), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=False):
            self.assertEqual(recorder.call("GET", "/repos/o/r"), {"ok": True})

    def test_empty_answer_is_an_empty_dict(self):
        with mock.patch.object(recorder.urllib.request, "urlopen", return_value=self.Response(b"")), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=False):
            self.assertEqual(recorder.call("PUT", "/repos/o/r", {"a": 1}), {})

    def test_http_error_is_fatal(self):
        error = recorder.urllib.error.HTTPError(
            "https://api.github.com", 404, "Not Found", {}, None
        )
        error.read = lambda: b"nope"
        with mock.patch.object(recorder.urllib.request, "urlopen", side_effect=error), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=False):
            with self.assertRaises(SystemExit) as ctx:
                recorder.call("GET", "/repos/o/r")
        self.assertIn("404", str(ctx.exception))


class Budget(unittest.TestCase):
    """The shared API budget: whether a call may be made, and when it may not."""

    def test_reset_wait_reads_the_reset_header(self):
        when = int(time.time()) + 60
        self.assertAlmostEqual(
            recorder.budget_reset_wait({"X-RateLimit-Reset": str(when)}), 60, delta=5
        )

    def test_reset_wait_reads_retry_after(self):
        self.assertEqual(recorder.budget_reset_wait({"Retry-After": "12"}), 12.0)

    def test_reset_wait_without_a_header_is_unknown(self):
        # No header is not zero: the window is unknown, and the caller has to
        # decide what to do about that rather than wait for no time at all.
        self.assertIsNone(recorder.budget_reset_wait({}))

    def test_reset_wait_of_a_header_that_is_not_a_number_is_unknown(self):
        self.assertIsNone(recorder.budget_reset_wait({"X-RateLimit-Reset": "soon"}))

    def test_spent_is_true_when_nothing_is_left(self):
        self.assertTrue(recorder.budget_spent({"x-ratelimit-remaining": "0"}))

    def test_spent_is_false_when_something_is_left(self):
        self.assertFalse(recorder.budget_spent({"x-ratelimit-remaining": "5"}))

    def test_spent_of_headers_that_cannot_be_read_is_false(self):
        # No headers at all, and headers that are not a mapping: neither is a
        # spent budget, and neither may raise on the way to saying so.
        self.assertFalse(recorder.budget_spent(None))
        self.assertFalse(recorder.budget_spent(object()))

    def test_the_pool_reports_what_is_left_and_when_the_window_turns(self):
        document = {"resources": {"core": {"remaining": 42, "reset": int(time.time()) + 30}}}
        with mock.patch.object(
            recorder.urllib.request, "urlopen", return_value=Call.Response(json.dumps(document).encode())
        ):
            remaining, wait = recorder.budget_pool("t")
        self.assertEqual(remaining, 42)
        self.assertAlmostEqual(wait, 30, delta=5)

    def test_the_pool_reads_the_plain_rate_document(self):
        document = {"rate": {"remaining": 7, "reset": int(time.time()) + 5}}
        with mock.patch.object(
            recorder.urllib.request, "urlopen", return_value=Call.Response(json.dumps(document).encode())
        ):
            remaining, wait = recorder.budget_pool("t")
        self.assertEqual(remaining, 7)
        self.assertIsNotNone(wait)

    def test_the_pool_without_a_token_sends_no_authorization(self):
        # A job with no token still asks, because the answer is unmetered and
        # the count is the same; it just does not claim to be anyone.
        seen = {}

        def urlopen(request, timeout=None):
            seen["headers"] = dict(request.header_items())
            return Call.Response(b'{"rate": {"remaining": 1, "reset": 0}}')

        with mock.patch.object(recorder.urllib.request, "urlopen", side_effect=urlopen):
            recorder.budget_pool(None)
        self.assertNotIn("Authorization", seen["headers"])

    def test_a_window_that_is_not_named_says_so(self):
        error = recorder._budget_too_far("GET /x", None, None, 900)
        self.assertIn("the window is not named", str(error))
        self.assertIn("an unknown number", str(error))

    def test_a_window_past_the_limit_names_the_distance(self):
        error = recorder._budget_too_far("GET /x", 5, 1200.0, 900)
        self.assertIn("1200s away", str(error))
        self.assertIn("5 left", str(error))

    def test_await_budget_calls_at_once_above_the_floor(self):
        logs = []
        result = recorder.await_budget(
            "t", floor=200, pool_fn=lambda *a, **k: (500, 10), log=logs.append
        )
        self.assertEqual(result, "read")
        self.assertIn("calling now", logs[0])

    def test_await_budget_waits_below_the_floor(self):
        slept = []
        result = recorder.await_budget(
            "t", floor=200, pool_fn=lambda *a, **k: (5, 30), log=lambda m: None, sleep=slept.append
        )
        self.assertEqual(result, "waited")
        self.assertEqual(slept, [30])

    def test_await_budget_refuses_a_window_past_the_limit(self):
        with self.assertRaises(recorder.BudgetTooFar):
            recorder.await_budget(
                "t", floor=200, wait_limit=60,
                pool_fn=lambda *a, **k: (5, 600), log=lambda m: None, sleep=lambda s: None,
            )

    def test_await_budget_refuses_a_window_that_is_not_named(self):
        with self.assertRaises(recorder.BudgetTooFar):
            recorder.await_budget(
                "t", floor=200, pool_fn=lambda *a, **k: (5, None), log=lambda m: None
            )

    def test_await_budget_with_an_unreadable_pool_calls_anyway(self):
        # Not knowing the count is not a reason to stop: the calls answer for it.
        logs = []

        def broken(*args, **kwargs):
            raise OSError("no route to host")

        result = recorder.await_budget("t", pool_fn=broken, log=logs.append)
        self.assertEqual(result, "read")
        self.assertIn("could not be read", logs[0])

    def test_await_budget_with_an_unknown_count_calls_now(self):
        logs = []
        result = recorder.await_budget(
            "t", pool_fn=lambda *a, **k: (None, None), log=logs.append
        )
        self.assertEqual(result, "read")
        self.assertIn("an unread count", logs[0])

    def test_wait_or_fail_waits_for_the_window_it_names(self):
        slept = []
        result = recorder.wait_or_fail(
            {"Retry-After": "20"}, log=lambda m: None, sleep=slept.append
        )
        self.assertEqual(result, "waited")
        self.assertEqual(slept, [20.0])

    def test_wait_or_fail_without_a_window_raises(self):
        with self.assertRaises(recorder.BudgetTooFar):
            recorder.wait_or_fail({}, log=lambda m: None, sleep=lambda s: None)

    def test_wait_or_fail_past_the_limit_raises(self):
        with self.assertRaises(recorder.BudgetTooFar):
            recorder.wait_or_fail(
                {"Retry-After": "5000"}, wait_limit=60, log=lambda m: None, sleep=lambda s: None
            )

    def test_a_spent_budget_is_waited_out_and_retried_once(self):
        # The refusal is about the installation's budget rather than about this
        # call, so the call is made again after the window rather than failing.
        def refusal():
            error = recorder.urllib.error.HTTPError(
                "u", 403, "rate limit", {"x-ratelimit-remaining": "0", "Retry-After": "0"}, None
            )
            error.read = lambda: b""
            return error

        answers = [refusal(), Call.Response(b'{"ok": true}')]

        def urlopen(request, timeout=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(recorder.urllib.request, "urlopen", side_effect=urlopen), \
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=False):
            self.assertEqual(recorder.call("GET", "/repos/o/r"), {"ok": True})

    def test_a_second_refusal_after_the_wait_is_fatal(self):
        def refusal():
            error = recorder.urllib.error.HTTPError(
                "u", 403, "rate limit", {"x-ratelimit-remaining": "0", "Retry-After": "0"}, None
            )
            error.read = lambda: b"still spent"
            return error

        with mock.patch.object(
            recorder.urllib.request, "urlopen", side_effect=lambda *a, **k: (_ for _ in ()).throw(refusal())
        ), mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=False):
            with self.assertRaises(SystemExit) as ctx:
                recorder.call("GET", "/repos/o/r")
        self.assertIn("after waiting for the budget window", str(ctx.exception))


class MainBudget(unittest.TestCase):
    """What main does before it reads anything: the pool first, then the event."""

    def test_main_asks_the_pool_before_it_reads_the_event(self):
        called = []
        with mock.patch.object(recorder, "await_budget", side_effect=lambda *a, **k: called.append(a)), \
                mock.patch.dict(
                    os.environ,
                    {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "", "GITHUB_EVENT_PATH": ""},
                    clear=False,
                ):
            with self.assertRaises(SystemExit) as ctx:
                recorder.main()
        self.assertTrue(called)
        self.assertIn("no GITHUB_REPOSITORY", str(ctx.exception))

    def test_main_stops_without_an_event_path(self):
        with mock.patch.object(recorder, "await_budget", side_effect=lambda *a, **k: None), \
                mock.patch.dict(
                    os.environ,
                    {
                        "GITHUB_TOKEN": "t",
                        "GITHUB_REPOSITORY": "o/r",
                        "GITHUB_EVENT_PATH": "/nonexistent/event.json",
                    },
                    clear=False,
                ):
            with self.assertRaises(SystemExit) as ctx:
                recorder.main()
        self.assertIn("no GITHUB_EVENT_PATH", str(ctx.exception))


class UnreadableFiles(Main):
    def run_main_with_files(self, files):
        event = {"ref": "refs/heads/main", "commits": []}
        return self.run_main(
            event, files, [], {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"}
        )

    def test_unreadable_maintainers_exits(self):
        with mock.patch.object(recorder, "read_file", side_effect=[(None, None), ("E: a@b", "s")]):
            with self.assertRaises(SystemExit):
                self.run_main_with_files({})

    def test_unreadable_contributors_exits(self):
        with mock.patch.object(recorder, "read_file", side_effect=[("M: A <a@b>", "s"), (None, None)]):
            with self.assertRaises(SystemExit):
                self.run_main_with_files({})

    def test_contributors_without_trailing_newline_gets_one(self):
        event = {
            "ref": "refs/heads/main",
            "commits": [{"author": {"name": "N", "email": "n@example.org"}}],
        }
        calls = []
        code = self.run_main(
            event,
            {recorder.MAINTAINERS: MAINTAINERS, recorder.CONTRIBUTORS: "E: someone@example.net"},
            calls,
            {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t"},
        )
        self.assertEqual(code, 0)
        put = [c for c in calls if c[0] == "PUT"][0]
        body = base64.b64decode(put[2]["content"]).decode()
        self.assertTrue(body.startswith("E: someone@example.net\n"))


class EntryPoint(unittest.TestCase):
    """The file's own `__main__` block, with `main` replaced.

    The block is executed on its own, padded so its lines keep their numbers in
    the report. Running the whole file through `runpy` put it outside the
    traced frame, and this file is a copy of patuh's guard whose digest
    `ci/guards.pin` records, so it is never edited to make it testable: a copy
    that drifted fails the identity check.
    """

    def run_guard(self, main):
        source = SCRIPT.read_text()
        start = source.index('if __name__ == "__main__":')
        guard = "\n" * source[:start].count("\n") + source[start:]
        namespace = {"__name__": "__main__", "main": main, "Refused": recorder.Refused}
        with self.assertRaises(SystemExit) as caught:
            exec(compile(guard, str(SCRIPT), "exec"), namespace)
        return caught.exception

    def test_a_refusal_becomes_a_message_and_a_failed_exit(self):
        def main():
            raise recorder.Refused("not this one")

        self.assertIn("not this one", str(self.run_guard(main)))

    def test_a_clean_run_exits_zero(self):
        self.assertEqual(self.run_guard(lambda: 0).code, 0)


if __name__ == "__main__":
    unittest.main()


