"""The upstream tests this fork knows fail, and the reason each one does.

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
]


# Recorded, not asserted. A test here fails in some runs and passes in others, so
# an assertion that it always fails would be false most of the time. The reason
# is written down all the same, next to the known failures, so that a timeout in
# the suite can be recognised for what it is instead of investigated again.
FLAKY = [
    {
        "test": (
            "deltachat-rpc-client/tests/test_chatlist_events.py"
            "::test_multidevice_sync_chat"
        ),
        "failed_in": "18 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the sync message arrives and the second device downloads it in full, "
            "and the device still reports no CHATLIST_ITEM_CHANGED. The relay is out "
            "of it by then: both devices are told, both fetch, nothing is expunged and "
            "the message is still in the INBOX when the wait runs out. The code that "
            "turns that message into an event is upstream's, verbatim - the divergence "
            "table has no row on the sync path. Written up with the trace in "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md, which also "
            "names the one line of the server's own log that would say which of the "
            "three ways it fails"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_multidevice.py"
            "::test_one_account_send_bcc_setting"
        ),
        "failed_in": "3 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "it waits for an INFO line that carries a hardcoded UID. Core logs "
            "'Marked messages {uid_set} in folder {folder} as seen.' (src/imap.rs:998), "
            "where uid_set is a UID set from UidGrouper, and the test matches the end of "
            "the line against 'Marked messages 1 in folder INBOX as seen.'. That holds "
            "only when the BCC copy is the only message marked seen and its UID is 1. "
            "The test brings its own second device online, so a sync message from that "
            "device can reach the INBOX before the BCC copy does; the copy is then UID 2, "
            "the line reads 'Marked messages 2', nothing matches, and the loop waits to "
            "the harness limit. Nothing to fix on this side and their test is not edited: "
            "the failure is the wait, not the code it is waiting on"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_no_old_msg_is_fresh"
        ),
        "failed_in": "7 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the second device waits for MSGS_NOTICED, which only a sync message from "
            "the first device can produce, and the same trace applies as the entry "
            "above: the message arrives and the device reports nothing. See "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_rename_synchronization"
        ),
        "failed_in": "5 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the second device waits for CONTACTS_CHANGED after a rename on the first, "
            "which only the sync message can carry; same trace and same reasoning. See "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py::test_selfavatar_sync"
        ),
        "failed_in": "4 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the second device waits for SELFAVATAR_CHANGED, carried as a SyncData::Config "
            "item in the same message; same trace and same reasoning. See "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_markseen_contact_request"
        ),
        "failed_in": "2 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the second device waits for MSGS_NOTICED after the first marks a message "
            "seen, which only the sync message can carry; same trace and same "
            "reasoning. See upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_multitransport.py"
            "::test_transport_synchronization"
        ),
        "failed_in": "2 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "two hang points, and the sync message is only one of them. The other is its "
            "wait for an INFO line saying 'scheduler is running', which core emits once "
            "per io start (src/scheduler.rs:774) while Account.wait_for_event drops every "
            "event of another kind (deltachat_rpc_client/account.py:36-39), so a restart "
            "that lands while the test is in its previous wait is thrown away and the "
            "test waits for it again forever. Written up in "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_reaction_seen_on_another_dev"
        ),
        "failed_in": "7 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "waits for MSGS_NOTICED on the second device for a reaction the first one "
            "sent, which only the sync message can carry; same trace and same reasoning "
            "as the entry above. It was on the move-and-store list before and the "
            "announce fix took it off, so the sync path is what is left. See "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_2nd_device_events_when_msgs_are_seen"
        ),
        "failed_in": "6 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "waits for MSGS_NOTICED on the second device after the first marks messages "
            "seen, the same carrier and the same reasoning; it too was on the "
            "move-and-store list first. See "
            "upstream-reports/multidevice-sync-chat-device-2-no-event.md"
        ),
    },
    {
        "test": (
            "deltachat-rpc-client/tests/test_something.py"
            "::test_no_markseen_in_team_profile[False]"
        ),
        "failed_in": "7 of the 20 recorded full-suite runs to 2026-12-29",
        "why": (
            "the team_profile=False half of a test that waits for MSGS_NOTICED on the "
            "second device; same carrier. It failed on the old move-and-store list and "
            "fails again now, which is one fault showing through two gaps rather than "
            "two faults. See upstream-reports/multidevice-sync-chat-device-2-no-event.md"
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
