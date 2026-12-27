"""Run the cross-core tests and say why an execnet worker died.

The cross-core failures come in two shapes that look alike in a job log and
are not alike at all: a worker whose process is gone, and a parent that closed
a channel under a test that was still holding it. Four things tell them apart,
and this script prints the fourth, which is the only one the log does not
already answer.

1. Where the failure lands. A shutdown-ordering bug shows up in teardown, in a
   finalizer or after the last assertion. A worker that dies mid-work fails at
   the call it was making, which is where `bring_online` ->
   `wait_for_all_work_done` failed on run 52125351653.

2. What a closed channel means on a popen gateway. execnet closes a channel
   when the far end's process is gone, and the parent's next send then raises
   `OSError: cannot send to <Channel closed>`. That is the worker having
   exited, not the parent closing early.

3. Whether the worker raised. execnet spawns it with `stdout=PIPE, stdin=PIPE`
   and leaves stderr inherited (`execnet/gateway_io.py`), so a worker that
   raised a Python error printed its traceback into the job log. No worker
   traceback anywhere therefore points at a signal rather than an exception.

4. The exit status, which is what this script prints. Read it like this:

     None   still running: the channel closed while the worker was alive, so
            the failure is in the parent or in execnet and not a dead worker.
     -9     SIGKILL, which is the kernel taking the process. Memory or the
            cgroup's limit looks exactly like this, and so does an OOM killer.
     -11    SIGSEGV: the worker crashed inside native code, which is a bug and
            not pressure.
     1      a Python exit: the worker raised, and its traceback is in the log
            above the block. That one is ours.
     0      a clean exit: the worker stopped on its own, so something told it
            to, and the ordering of that shutdown is what to read next.

It runs pytest itself and prints on the failure path only, so a green run says
nothing. It lives under `scripts/tests/` on purpose: `check-coverage.py` counts
anything under a `tests/` directory as test code, so this diagnostic cannot
move the gate's figure, and the name does not start with `test_` so unittest
discovery never collects it.

    python3 scripts/tests/probe_worker_death.py \
        deltachat-rpc-client/tests/test_cross_core.py
"""

from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

#: Every gateway opened while the current test was running.
GATEWAYS: list = []


def meaning(code):
    """What one exit status says about why the worker is gone."""
    if code is None:
        return (
            "still running, so the channel closed while the worker was alive: "
            "the failure is in the parent or in execnet, not a dead worker"
        )
    if code < 0:
        if code == -9:
            return (
                "killed by SIGKILL: the kernel took it, which is what memory "
                "pressure or the cgroup's limit looks like"
            )
        return f"killed by signal {-code}: it crashed rather than exited"
    if code == 0:
        return "exited cleanly: something told it to stop, so read the shutdown order"
    return "exited with a Python error, and its traceback is in the log above this block"


def describe(nodeid: str) -> None:
    """Print the exit status of every worker this test opened."""
    print(f"\n---- execnet workers for {nodeid} ----", flush=True)
    if not GATEWAYS:
        print(
            "no popen gateway was opened by this test, so its failure is not a "
            "worker death",
            flush=True,
        )
        return
    for gateway in GATEWAYS:
        # `Gateway._io` is the `Popen2IOMaster` the popen spec built, and the
        # subprocess is on it; there is no public accessor for either.
        popen = getattr(getattr(gateway, "_io", None), "popen", None)
        if popen is None:
            print(
                "a gateway was opened without a process behind it (a socket or "
                "proxy gateway), so there is no exit status to read",
                flush=True,
            )
            continue
        code = popen.poll()
        print(f"worker pid {popen.pid}: exit {code!r} - {meaning(code)}", flush=True)
        print(
            "  the worker's stderr is not captured by execnet, it was inherited "
            "by this process: anything it printed is above this block",
            flush=True,
        )


class WorkerDeathPlugin:
    """Report the workers of a test that failed, once per test."""

    def __init__(self) -> None:
        self.reported: set[str] = set()

    def pytest_runtest_setup(self, item) -> None:
        # The gateways a test opens are opened during its own setup and call,
        # so the list is emptied at the start of each test rather than at the
        # end of the last one.
        GATEWAYS.clear()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        if report.failed and item.nodeid not in self.reported:
            self.reported.add(item.nodeid)
            describe(item.nodeid)


def main(argv: list[str]) -> int:
    import execnet

    original = execnet.makegateway

    def recording(*args, **kwargs):
        gateway = original(*args, **kwargs)
        GATEWAYS.append(gateway)
        return gateway

    # The fixture imports `makegateway` from the module when it runs, so the
    # patch has to be on the module and not on a name the fixture already holds.
    execnet.makegateway = recording
    targets = argv or ["deltachat-rpc-client/tests/test_cross_core.py"]
    print(f"probe: watching execnet workers for {targets}", flush=True)
    os.chdir(REPO)
    return pytest.main(
        ["-q", "-p", "no:cacheprovider", "--timeout=120", *targets],
        plugins=[WorkerDeathPlugin()],
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
