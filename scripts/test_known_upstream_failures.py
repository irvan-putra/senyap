"""The two upstream tests this fork knows fail, and the reason each one does.

Delta Chat's tests are never edited, skipped or marked in this fork: they run as
they are written, so that what the suite reports is what upstream's code does.
A known failure is therefore recorded here instead of annotated there, and this
runs each one and asserts it still fails for the reason on file. The day
upstream fixes one, this test goes red and says which entry to delete - which is
the signal a marker would have carried, kept where the fork's rule puts it.

It needs a chatmail relay, so it runs in the job step that starts the fake relay
rather than in the fork's own suite, which has no relay and skips here.
"""

import os
import pathlib
import subprocess
import sys
import unittest

DOMAIN = os.environ.get("CHATMAIL_DOMAIN")
HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent

KNOWN = [
    {
        "test": "deltachat-rpc-client/tests/test_memory.py::test_attachment_memory_is_returned",
        "fails_with": "the server kept",
        "why": (
            "its under-64-MiB bound sits inside the measurement's own spread: the same "
            "head read 68, 64 and 81 MiB across three runs, 17 MiB of movement on a "
            "64 MiB bound, so it fails on noise rather than on a second copy of an "
            "attachment. The question it asks is measured by the delta across the two "
            "transfers in scripts/test_attachment_memory.py"
        ),
    },
    {
        "test": "deltachat-rpc-client/tests/test_multitransport.py::test_post_msg_downloaded_once",
        "fails_with": "assert 2 == 1",
        "why": (
            "two transports each full-fetch the same post-message, so one download "
            "request produces two full downloads; the evidence and the four guards "
            "that could let the second through are in "
            "upstream-reports/duplicate-post-message-download.md"
        ),
    },
]


@unittest.skipUnless(DOMAIN, "needs a chatmail relay: set CHATMAIL_DOMAIN")
class KnownUpstreamFailures(unittest.TestCase):
    def run_one(self, node_id):
        """Run one upstream test on its own and hand back what it printed."""
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--timeout=120", node_id],
            cwd=str(REPO),
            capture_output=True,
            text=True,
        )
        return result.returncode, result.stdout + result.stderr

    def test_each_known_failure_still_fails_for_its_reason(self):
        for entry in KNOWN:
            with self.subTest(test=entry["test"]):
                code, output = self.run_one(entry["test"])
                self.assertNotEqual(
                    code,
                    0,
                    "%s passed, so the reason it is on this list no longer holds (%s). "
                    "Delete its entry: the failure is gone and the list should say so."
                    % (entry["test"], entry["why"]),
                )
                self.assertIn(
                    entry["fails_with"],
                    output,
                    "%s failed for a different reason than the one on file (%s); read the "
                    "output and update the entry rather than leaving two failures under "
                    "one explanation." % (entry["test"], entry["why"]),
                )


if __name__ == "__main__":
    unittest.main()
