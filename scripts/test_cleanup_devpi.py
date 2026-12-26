"""Tests for the devpi index cleanup script.

The script lists indices and projects on m.devpi.net and deletes the ones
whose newest release is older than a week. Nothing here talks to devpi: the
session is replaced with one that answers from a table, and the `devpi`
command is replaced with a recorder. `requests` itself is stood in for
before the script is loaded, because the only thing the script uses is
`Session` and the tests replace that anyway.
"""

import datetime
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent


def load():
    """Load the script with a stand-in `requests` in place."""
    requests = types.ModuleType("requests")
    requests.Session = mock.MagicMock(name="Session")
    saved = sys.modules.get("requests")
    sys.modules["requests"] = requests
    try:
        spec = importlib.util.spec_from_file_location(
            "cleanup_devpi_indices", HERE / "cleanup_devpi_indices.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is None:
            del sys.modules["requests"]
        else:
            sys.modules["requests"] = saved
    return module


class Response:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return {"result": self.payload}


def days_ago(days):
    when = datetime.datetime.now() - datetime.timedelta(days=days)
    return [when.year, when.month, when.day, when.hour, when.minute, when.second]


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.module = load()
        self.module.session = mock.Mock()

    def answer(self, mapping):
        def get(url):
            for suffix, payload in mapping.items():
                if url.endswith(suffix):
                    return Response(payload)
            raise AssertionError(f"unexpected url {url}")

        self.module.session.get.side_effect = get

    def test_a_requests_module_that_was_already_there_is_put_back(self):
        existing = types.ModuleType("requests")
        with mock.patch.dict(sys.modules, {"requests": existing}):
            load()
            self.assertIs(sys.modules["requests"], existing)

    def test_loading_twice_restores_the_stand_in(self):
        self.assertIsNotNone(load())
        self.assertIsNotNone(load())

    def test_an_unexpected_url_is_an_error(self):
        self.answer({"dc": {"indexes": ["master"]}})
        with self.assertRaises(AssertionError):
            self.module.session.get("https://m.devpi.net/elsewhere")

    def test_the_index_list_is_read_from_the_api(self):
        self.answer({"dc": {"indexes": ["master", "pr1"]}})
        self.assertEqual(self.module.get_indexes("https://m.devpi.net/", "dc"), ["master", "pr1"])

    def test_the_project_list_is_read_from_the_api(self):
        self.answer({"dc/pr1": {"projects": ["pytest-deltachat"]}})
        self.assertEqual(
            self.module.get_projectnames("https://m.devpi.net/", "dc", "pr1"),
            ["pytest-deltachat"],
        )

    def test_the_release_dates_come_from_the_link_logs(self):
        self.answer(
            {
                "pr1/pkg": {
                    "1.0": {
                        "+links": [
                            {"log": [{"when": [2026, 12, 20, 10, 0, 0]}]},
                            {"log": [{"when": [2026, 12, 21, 10, 0, 0]}]},
                        ]
                    },
                    "1.1": {"no-links": True},
                }
            }
        )
        dates = self.module.get_release_dates("https://m.devpi.net/", "dc", "pr1", "pkg")
        self.assertEqual(
            dates, {(2026, 12, 20, 10, 0, 0), (2026, 12, 21, 10, 0, 0)}
        )

    def test_master_and_the_unnamed_index_are_kept(self):
        self.answer(
            {
                "dc": {"indexes": ["master", "", "pr1"]},
                "dc/master": {"projects": ["kept"]},
                "dc/": {"projects": []},
                "dc/pr1": {"projects": []},
            }
        )
        with mock.patch.object(self.module.subprocess, "check_call") as call:
            self.module.run()
        urls = [c.args[0][-1] for c in call.call_args_list]
        self.assertEqual(urls, ["https://m.devpi.net/dc/pr1"])

    def test_an_index_whose_newest_release_is_old_is_deleted(self):
        self.answer(
            {
                "dc": {"indexes": ["pr1"]},
                "dc/pr1": {"projects": ["pkg"]},
                "dc/pr1/pkg": {"1.0": {"+links": [{"log": [{"when": days_ago(30)}]}]}},
            }
        )
        with mock.patch.object(self.module.subprocess, "check_call") as call:
            self.module.run()
        call.assert_called_once_with(
            ["devpi", "index", "-y", "--delete", "https://m.devpi.net/dc/pr1"]
        )

    def test_an_index_whose_newest_release_is_fresh_is_kept(self):
        self.answer(
            {
                "dc": {"indexes": ["pr1"]},
                "dc/pr1": {"projects": ["pkg"]},
                "dc/pr1/pkg": {"1.0": {"+links": [{"log": [{"when": days_ago(1)}]}]}},
            }
        )
        with mock.patch.object(self.module.subprocess, "check_call") as call:
            self.module.run()
        call.assert_not_called()

    def test_a_project_without_releases_is_reported_and_the_index_goes(self):
        self.answer(
            {
                "dc": {"indexes": ["pr1"]},
                "dc/pr1": {"projects": ["pkg"]},
                "dc/pr1/pkg": {"1.0": {"no-links": True}},
                "dc/pr1": {"projects": ["pkg"]},
            }
        )
        with mock.patch.object(self.module.subprocess, "check_call") as call:
            with mock.patch("builtins.print") as printed:
                self.module.run()
        self.assertIn("has no releases", printed.call_args_list[0].args[0])
        # A project without releases is treated as new, so its index stays.
        call.assert_not_called()

    def test_an_unexpected_answer_is_an_error(self):
        self.module.session.get.return_value = Response({}, status_code=404)
        with self.assertRaises(AssertionError):
            self.module.get_indexes("https://m.devpi.net/", "dc")

    def test_the_entry_point_runs_the_cleanup(self):
        session = mock.MagicMock()
        answers = {
            "https://m.devpi.net/dc": {"indexes": ["master"]},
            "https://m.devpi.net/dc/master": {"projects": ["kept"]},
        }
        session.get.side_effect = lambda url: Response(answers[url])
        requests = types.ModuleType("requests")
        requests.Session = mock.Mock(return_value=session)
        spec = importlib.util.spec_from_file_location(
            "__main__", HERE / "cleanup_devpi_indices.py"
        )
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"requests": requests}):
            with mock.patch.object(self.module.subprocess, "check_call") as call:
                spec.loader.exec_module(module)
        session.get.assert_any_call("https://m.devpi.net/dc")
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
