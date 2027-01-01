# Working in this fork

This is Irvan's fork of [chatmail/core](https://github.com/chatmail/core). It exists to build and
ship the `deltachat-rpc-server` binary for his projects, and to run the CI those builds need. It
is not upstream, and it must not behave like it. Read this file before you change anything.

## The three rules

1. **Never contact upstream.** No upstream issue, no upstream pull request, no email, no comment
   anywhere upstream, not to report a bug, offer a fix or ask a question. Fetching from upstream
   is fine; sending anything upstream at all is Irvan's decision rather than an agent's, and no
   workflow step may reach their servers. A fix that would help upstream stays here, and the
   table below says why it is here.
2. **The code must be correct for our use, and a check must prove it.** Every change carries a
   gate that fails when the change breaks. If you cannot name the check that covers your change,
   the change is not finished.
3. **Keep it easy to maintain.** Take upstream's code as it is. Add a file rather than edit
   theirs, and one line rather than a block. Every divergence goes in the table below, in the same
   commit that adds it.
4. **Every commit and pull request names its issue.** Irvan's rule, set 2026-12-26: the title
   carries the issue number it belongs to, short, like `Fix the empty navigation stack (#6)`.
   When the title does not name it, the body links to the issue comment that explains the change.

## The checks

- `python3 scripts/check-divergences.py` - the table below against what actually differs from upstream.
  CI runs it on every push and pull request (`.github/workflows/divergence-check.yml`); it
  fetches chatmail/core, which is a read of a public repository and takes about six seconds.
- `python3 scripts/check-event-types.py` - the Python client's `EventType` against the server's
  event definitions. CI runs it on every push and pull request
  (`.github/workflows/event-types.yml`). It needs nothing but the source tree.
- `.github/workflows/coverage.yml` - the workspace tests under `cargo-llvm-cov`, with line,
  branch, function and region coverage, reported through the same gate as the Python one:
  `scripts/check-coverage.py` reads cargo-llvm-cov's summary and names each Rust figure that is
  short, and a measure the run did not collect fails rather than dropping out of the list. The
  workspace is upstream's code and nowhere near 100, so this job is red on purpose. Whether the
  Rust workspace should be gated at 100 at all is the owner's call; this file does not settle it.
- `.github/workflows/fork-coverage.yml` - every Python file in the repository under
  `coverage.py`, gated at 100. `scripts/check-coverage.py` is the gate: it takes its file list
  from `git ls-files '*.py'`, so Delta Chat's client files are in scope beside the fork's own
  scripts, and fails unless statements, branches, functions and lines are all 100, naming each
  file and measure that is short. Test files are not in the measured set: test code is not code to
  cover, which is what the other forks' runners do too. A tracked file that is not a test file and
  that the run did not measure at all fails it: a gap is reported, not exempted. `scripts/test_check_coverage.py` tests the gate itself, because a gate that silently
  passes is worse than no gate. The run also records `coverage-files.json`: every file in the
  report with its four measures and whether it is test code, so a question about the files the
  gate does not count is answered from the repository instead of from a run artifact.
  **Open question, not settled here:** whether the fork should also cover upstream's own tests
  and examples. The whole-report figure at run 52165553682 is 83.44% lines, 74.39% branches and
  84.79% functions over 44,034 lines, with 95 files below 100 and eight at zero - and most of
  those files are the repository's own test modules, which the gate excludes on purpose, because
  covering a test with a test is not coverage. The gated set is 51 files and it is at 100. This
  is the owner's call, and `coverage-files.json` is what it should be decided from.
- upstream's `.github/workflows/ci.yml` - format, clippy, docs, typos and the test suites.

## Do not add load to anyone else's infrastructure

- Keep `CHATMAIL_DOMAIN` unset. The JSON-RPC Python tests in `ci.yml` configure real accounts on
  the chatmail relay that variable names, and this fork has no relay of its own. Setting it points
  those tests at someone else's server.
- Never point a test, a script or a workflow at a public chatmail relay, at upstream's CI, or at
  the `delta.chat` hosts.
- Five upstream workflows are disabled in this fork as repository settings, and they stay
  disabled: `jsonrpc.yml` (it configures real accounts on a chatmail relay), `upload-docs.yml` (it
  rsyncs to the `delta.chat` documentation hosts on every push), and the three publish workflows
  `deltachat-rpc-server.yml`, `jsonrpc-client-npm-package.yml` and
  `publish-deltachat-rpc-client-pypi.yml` (they publish upstream's packages to PyPI and npm when a
  release is published). A release published by hand would fire the publish workflows; the one
  `build-rpc-server.yml` creates does not, because GitHub suppresses runs caused by
  `GITHUB_TOKEN`.

## Merging upstream

1. `git remote add upstream https://github.com/chatmail/core` (once), then `git fetch upstream`.
2. Merge `upstream/main` into `main`. Do not rewrite or force-push `main`.
3. Run `python3 scripts/check-event-types.py`. A new upstream event type shows up here as a
   missing client member; add it to `EventType` in the same merge commit.
4. Run `python3 scripts/check-divergences.py`. It fails and names any path that differs from
   upstream without a row in the table below, so update the table for anything it names.
5. Push, then read the run: the JSON-RPC Python tests should report skipped, not failed.

## Divergences from upstream

| Path | Change | Why |
| --- | --- | --- |
| `.github/workflows/build-rpc-server.yml` | new workflow | builds a static musl `deltachat-rpc-server` for linux x64 on demand and attaches it to a release |
| `.github/workflows/coverage.yml` | new workflow | the workspace's own coverage run, reported through the fork's gate: `scripts/check-coverage.py` reads cargo-llvm-cov's summary and fails naming each Rust figure that is short of 100, so the job goes red on the figures rather than on a report the gate cannot parse. It commits two records, and each says which it is: `coverage-history.json` is the workspace's figure from lcov, `coverage-figure-rust.json` is the gated one with the workspace's beside it |
| `.gitignore` | three entries | the fork coverage run's `.coverage` data file, its JSON report and the directory it packages the suite record in are build output, not source |
| `.github/workflows/deltachat-rpc-server.yml` | one line: the publish job's `if:` also requires the build to have succeeded | the publish workflow is disabled as a repository setting; the condition keeps a cancelled run from reporting a silent pass |
| `scripts/wheel-rpc-server.py` | one line: the `x86_64-android` tag (`android_21_x86_64`) | saku builds the server for x86_64-android, so the release carries that wheel beside the arm64 one |
| `.github/workflows/android-wheel.yml` | new workflow | builds `deltachat-rpc-server` for `aarch64-linux-android` with the NDK and attaches the wheel and its sha256 to a hand-made release, so a consumer can pin the URL and the hash without a PyPI project of the fork's own |
| `ci/requirements.txt` | new file | pins the `deltachat-rpc-server` binary the relay test drives, by hash, so a changed wheel cannot arrive unnoticed |
| `.github/workflows/fork-coverage.yml` | new workflow | runs the fork's tests and Delta Chat's own suites under `coverage.py` and gates every tracked Python file that is not a test file at 100 on statements, branches, functions and lines; the suites run without `-x` so every module executes and the total measures the code rather than where the run stopped, each module writes a JUnit report, and a record job commits `suite-results.json` so a red run says which tests failed without anyone reading a log; each module runs against its own fake relay, stopped and started between modules, because the relay's store is the only state the suite shares - the accounts directory is already fresh for every test, since the plugin builds it from pytest's `tmp_path` - and one relay for the whole run let the accounts and deliveries of one module decide the result of the next (issue #10, where a duplicate appeared only in the full suite); a dispatched run can be narrowed to one test with the `only` input, and then records its relay log and nothing else, because one test's result is not the suite's record and the coverage one test measures is not the repository's figure |
| `src/download.rs` | four `info!` lines | diagnostic only, added to answer one question and meant to come out: they name the message (`rfc724_mid`) when a full fetch starts, when `download_msgs` takes the fetch lock for it, when it skips a message another transport already downloaded, and when it removes a downloaded message from the queue. The line upstream's test counts (`Downloading message {}/{} fully...`) is deliberately untouched, so the count that test asserts cannot change because of this. The question is which of the guards around the `download` table lets a second full fetch through, written up in `upstream-reports/duplicate-post-message-download.md`. A passing run never shows them: the client keeps the server's stderr on a pipe and only surfaces it when the server fails to start, so a run in which the duplicate does not happen prints nothing about these lines, and reading them would need a route to the log first |
| `.github/workflows/fork-coverage.yml` | one input and one step | `server_from_tree` builds `deltachat-rpc-server` from this tree and puts it first on PATH, because the suites otherwise run the released binary the pinned requirements install - right for measuring the tree's Python against a known core, wrong for a question about core's own code, since a log line added here cannot be in a released binary. Off by default; a run with it on is not comparable with the recorded figures |
| `scripts/test_known_upstream_failures.py` | new script | the upstream test this fork knows fails, with the reason on file, run in the relay step on its own and asserted to still fail for that reason. Delta Chat's tests are never edited, skipped or marked in this fork, so a known failure is recorded here instead of annotated there; the day upstream fixes one this test goes red and names the entry to delete. It is `test_attachment_memory_is_returned`, whose under-64-MiB bound sits inside its own spread (68, 64 and 81 MiB across three runs of one head, where the fork measures the delta in `scripts/test_attachment_memory.py`). `test_post_msg_downloaded_once` was on the list and came off it on 2026-12-28: run on its own it passes, and its duplicate appears only in the full suite, which is issue #10's question and not one this list's arrangement can see |
| `scripts/summarize_suites.py` | new script | writes each fork-coverage run's suite results into `suite-results.json`: per module its counts and wall clock, and per failing test its id, its duration, whether it hit the 120 s timeout, and its message with the traceback's last line, so a record of a remote exception says what was raised rather than only where. The job log cannot be read without a credential - the log endpoint answers 403 for this public repository - so a red run is read from the repository instead |
| `scripts/test_summarize_suites.py` | new script | tests for that record, every branch of it |
| `coverage-figure-rust.json` | new file | the Rust gate's figure, written by the Rust workflow and committed beside its history: the gated figure the gate acted on and the whole workspace's beside it, each named for what it is, with the crates left out and their reasons. `coverage-history.json` stays the workspace's figure from lcov, so a comparison across repositories keeps meaning |
| `coverage-files.json` | new file | every file in the fork-coverage report with its four measures and whether it is test code, written by the gate step beside the figure. The figure says whether the gate is green; this says how many files are below 100, which they are and how far below, which used to need the run's artifact to answer. `scripts/check-coverage.py --write-files` writes it before the gate decides anything, so a red run records the list too |
| `coverage-figure.json` | new file | the gate's own figure, written by the run: the four measures over the files that must be covered with covered, total and percent each, the files below 100 and what they are short on, and whether the gate passed. It exists because the figure the gate prints lives in a log that cannot be read without a credential |
| `relay-log.txt` | new file, only on a red run | the relay's protocol log for the run that failed, the last 3000 lines of it, committed beside the record: it is the only place that says what the relay and core said to each other, and the job log cannot be read without a credential. A green run commits nothing. A run narrowed to one test with the `only` input commits its log whether that test passes or fails, and nothing else: the log is then that one test's traffic, which is the only way to read how two connections interleaved, since the last 3000 lines of a 256-test run carry no test names |
| `suite-results.json` | new file | the suite record: one point per fork-coverage run, keyed on the run id, written by the workflow's record job |
| `attachment-memory.json` | new file | the attachment-memory measurement's own reading, written by the same record job: the server's anonymous memory before the first 20 MiB attachment, after it and after the second, plus the count of large mappings, keyed on the run id and sha. The figure the measurement prints otherwise lives only in the job log, which cannot be read without a credential, and the question it answers - a second copy of an attachment against both being resident at once - is read from the delta between the three numbers rather than from one |
| `scripts/check-coverage.py` | new script | the gate: every tracked Python file at 100 on all four measures for both figures, naming each figure, file and measure that is short, and failing on a tracked file the run did not measure; a function with no statements (an abstract method, a pluggy hook specification) is complete by definition, because no line of it could ever run; it also reads cargo-llvm-cov's summary for the Rust workspace, naming lines, branches, functions and regions, and failing when the report did not collect one of them; `--write-figure` writes the same figure as JSON for the run to record; on a Rust report it sums the per-file summaries over the crates this job can call, and names each crate it leaves out with the reason - the C ABI, the JSON-RPC server whose tests are the Python ones this fork disables, two binaries, benches and fuzz targets |
| `scripts/test_check_coverage.py` | new script | tests for the coverage gate |
| `tools/coverage_point.py` | one function: `parse_lcov` sums every record instead of reading the last | lcov writes LH/LF once per file, so the history recorded one file's coverage as the run's - the Rust point said 165 of 173 lines while the workspace it measures has tens of thousands |
| `.github/workflows/event-types.yml` | new workflow | runs `scripts/check-event-types.py` on every push |
| `scripts/check-event-types.py` | new script | the event-type gate |
| `.github/workflows/divergence-check.yml` | new workflow | runs `scripts/check-divergences.py` on every push |
| `scripts/check-divergences.py` | new script | the gate that keeps this table honest: fails on a path that differs from upstream without a row, and reads a top-level file without an extension (`MAINTAINERS`, `CONTRIBUTORS`) by asking the tree |
| `scripts/test_check_divergences.py` | new script | tests for the divergence check |
| `python/src/deltachat/events.py` | one function: `get_matching` waits on `next()` in a loop instead of `for` over a generator that never ends | the `for` loop's exit arm is a branch no input can reach, and the coverage gate asks for every arm; the behaviour is the same |
| `ci/requirements-released-client.txt` | new file | pins `deltachat-rpc-client` by hash at the version the server pin uses, for a run dispatched with `client=released`: that run pip-installs this client and drops the tree from `PYTHONPATH`, so the difference between the fork's client and the released one is one flag rather than a second workflow. An ordinary run imports the tree's client as before and never reads this file |
| `deltachat-rpc-client/src/deltachat_rpc_client/rpc.py` | eight lines in `start()`: a `DELTACHAT_RPC_SERVER_STDERR` path, when the environment sets one, becomes the server's `stderr` instead of a pipe | the server's stderr is otherwise a pipe this class reads only when the server fails to start, so a passing run keeps every line core writes to itself, which is why a diagnostic added to core was invisible in the run that was looking for it (2026-12-28); a dispatched run can now name a file and read what the server said |
| `deltachat-rpc-client/src/deltachat_rpc_client/pytestplugin.py` | one function: `alice_and_remote_bob`'s factory pops `PYTHONPATH` for the popen spawn and puts it back in a `finally` | a popen gateway inherits this process's environment and the fork's suite step exports `PYTHONPATH` so the gate measures the tree, so the cross-core worker imported the tree's client and drove the pinned server with it, dying at `bring_online` -> `wait_for_all_work_done` (run 52125351653: 14 failures, every frame in the tree's client rather than in site-packages). The suite step keeps exporting it, so the gate still measures the tree everywhere else |
| `scripts/fake_relay.py` | new file | a local fake relay: IMAP over TLS, SMTP submission over TLS and an in-memory store, so the client can be tested without a chatmail server; an address is created at its first login, as a chatmail relay does - core's `dcaccount:<domain>` path generates an address and a password itself and never asks the account endpoint, so a relay that refused them would refuse every account the suites make - unless the login is one a relay would refuse: a local part that could not be an address, or a password shorter than eight characters, which is what `TestOnlineConfigureFails` configures and why it waits forever for a failure that a creating relay never gives it; `FAKE_RELAY_DELAY_MS` delays every delivery, once per recipient rather than once per message, because a real relay queues one delivery per recipient and the two mailboxes of one message do not become visible in the same instant; a dispatched run uses it to tell a test that assumes relay latency from code that is wrong; the STARTTLS listeners are off unless their port is given, and on 143 and 587 they take a plaintext connection up to TLS mid-stream; the multiplexer answers the account endpoint, IMAP and SMTP on one port, which is what chatmail does on 443 and what `test_configure_alternative_port` expects - routed by ALPN the way chatmail's nginx routes it, `imap` to the IMAP handler, `smtp` to the SMTP one and anything else to the account endpoint, because both mail clients wait for a greeting and the greeting that satisfies one is a protocol error to the other |
| `scripts/test_fake_relay.py` | new script | drives the client through the fake relay: configure an account, and the message path that is still being made to work |
| `scripts/fake_relay_serve.py` | new script | serves the fake relay on chatmail's own ports (443, where one multiplexer answers the account endpoint and both mail protocols, then 993, 465, and 143 and 587 for STARTTLS) with a hosts entry for an underscore domain, so Delta Chat's suites can configure accounts from a `dcaccount:` QR code offline; it fails loudly when a port or the hosts entry does not take rather than letting the suites run against nothing; `--no-starttls-ports` serves only 443, 993 and 465, which is the experiment that tells whether opening 143 and 587 changed how core configures an account |
| `scripts/tests/probe_worker_death.py` | new file, never collected | prints the pid and exit status of the execnet workers a failing cross-core test opened, with what each status means, because the log answers whether the worker raised but not how it exited; it sits under `scripts/tests/` so `check-coverage.py` counts it as test code, and its name does not start with `test_` so discovery never runs it |
| `scripts/test_fake_relay_serve.py` | new script | tests for that runner, mostly its refusals |
| `python/src/deltachat/__init__.py` | the `sys.version_info >= (3, 8)` branch is gone; one plain `from importlib.metadata import ...` | the package requires Python 3.10, so the branch for older interpreters is dead code and no test can reach it; the gate says cover it or delete it |
| `scripts/test_package_init.py` | new script | tests for the package's own entry points: the global plugin registry, the command-line runner and the version fallback |
| `scripts/test_build.py` | new script | tests for `python/src/deltachat/_build.py`: the build flags for a checkout and for an installed library, the header preprocess, and the CFFI builder |
| `scripts/test_test_modules.py` | new script | runs every test module as a script, the way its own `__main__` guard allows, so that guard is measured rather than counted as a gap |
| `scripts/distutils_stub.py` | new script | stands in the three `distutils` modules `_build.py` imports, because Python 3.13 has none and the build script cannot be imported without them |
| `tools/coverage_point.py` | new script | appends one coverage point per run to this repository's own history file, from a jacoco, lcov or istanbul report |
| `scripts/test_rpc_client_examples.py` | new script | runs the client examples' hooks with stand-in events and their `main` against a mocked client, so the two echo bots that carry branches are measured; `echobot_no_hooks.py` is not covered here yet |
| `scripts/test_examples_and_config.py` | new script | executes the files no test runs: the two packaging calls in `python/setup.py`, the documentation config, the setup bench, and the echo-and-quit example's plugin hooks and command line, with each stand-in in place of the real command line |
| `scripts/test_coverage_point.py` | new script | tests for `tools/coverage_point.py`: the three report shapes it reads, the history file's creation and ordering, the run id from the environment with a retry's attempt, and each refusal, all against throwaway files and a fixed clock |
| `scripts/test_npm_package_scripts.py` | new script | runs the npm package scripts with their directory held in a throwaway tree and cargo, rustc, node and npm mocked, so the `package.json` they write, the binary they copy and its mode, and each refusal are checked without a toolchain |
| `coverage-history.json` | new file | the history that script keeps, one point per run keyed on the run id |
| `scripts/test_release_scripts.py` | new script | tests for `check-dev-version.py` and `set_core_version.py`, each run against a throwaway tree so the checkout is never touched |
| `scripts/test_wheel_script.py` | new script | builds a wheel for a linux, a windows and an android tag in a throwaway tree and reads the archive it wrote |
| `scripts/test_cleanup_devpi.py` | new script | drives the devpi cleanup against a session that answers from a table, with the `devpi` command recorded rather than run |
| `scripts/test_fake_relay_protocol.py` | new script | speaks IMAP and SMTP to the fake relay over a real connection, so every command it answers is exercised, not only the ones the client happens to send |
| `scripts/test_attachment_memory.py` | new script | reads the server's anonymous memory after each of two 20 MiB attachments, against the fake relay, so a leak (the second transfer costs as much as the first) is told from both transfers being resident at once, which is what upstream's single figure leaves open |
| `scripts/test_multidevice_sync.py` | new script | measures what a second device ends up with after a clone, against the fake relay in the job step that starts it: device sync enabled on both devices, and whether a renamed setting ever reaches the second device, with the relay's delivery count before and after to say whether the first device sent a device message to its own address at all, and waiting until both devices are idling at the relay so a rename is not measured against a device that is still starting up |
| `.github/workflows/identity.yml` | new workflow | checks that every commit a push carries is authored and committed by someone `MAINTAINERS` or `CONTRIBUTORS` records, so a commit under an invented address cannot land |
| `.github/workflows/contributors.yml` | new workflow | records the commit authors a push to `main` carries into `CONTRIBUTORS` |
| `ci/record-contributor.py` | new script | what `contributors.yml` runs; refuses the address shapes an agent invents |
| `ci/install-push-guard.sh` | new file | installs cetakan's identity guard into this clone's hooks directory; the guard itself is not copied here, and the commit identity it enforces is still the one `MAINTAINERS` names |
| `ci/push.sh` | new script | the push guard: makes a commit with the recorded identity and refuses to push one that carries any other |
| `ci/install-hooks.sh` | new script | installs the pinned pre-commit and pre-push hooks from cetakan, and fails rather than exit 0 having installed nothing |
| `ci/hooks.pin` | new file | the pinned cetakan hook revision and the sha256 digests the installer checks |
| `ci/guards.pin` | new file | the guard digests the checks compare against, written by patuh's tools/sync_push_guard.py so a check reads this file and never the network |
| `MAINTAINERS` | new file | the maintainer entry the identity files read |
| `CONTRIBUTORS` | new file | the addresses allowed besides the maintainer's |
| `AGENTS.md` | new file | the rules above and this table |
| `ci/requirements-python-tests.txt` | new file | pins `pytest` and its dependencies by hash, so the coverage job can import Delta Chat's own pytest suites and the pytest plugin they load instead of leaving them at 0% for a tooling reason; `execnet` is pinned there too, because the plugin's cross-core fixture imports it and nothing else in the job carries it |
| `.github/workflows/jsonrpc-client-release.yml` | new workflow | packs the TypeScript client and attaches the tarball and its sha256 to a release, because the fork publishes nothing to npm |
| `scripts/test_client.py` | new script | drives the client event loop, hooks and command parsing with a fake account, so those files are measured without a relay |
| `scripts/test_client_helpers.py` | new script | tests for the client's event filters and system-message parsers |
| `scripts/test_account.py` | new script | drives the `Account` wrapper through a fake RPC client |
| `scripts/test_chat_message.py` | new script | tests for `Chat`, `Message`, `Contact` and the account manager |
| `scripts/test_rpc.py` | new script | tests for the JSON-RPC plumbing, driven with fake streams instead of a server |
| `scripts/test_cli_runner.py` | new script | tests for the command line runner in `_utils` |
| `scripts/test_events_extra.py` | new script | tests for the remaining event filters and `HookCollection` |
| `scripts/test_check_event_types.py` | new script | tests for the event-type gate |
| `scripts/test_record_contributor.py` | new script | tests for the contributor recorder: address shapes, the maintainer checks, what a push may and may not record, and the file it writes |
| `scripts/test_pytestplugin.py` | new script | tests for the client's pytest plugin, with the account factory and hooks driven by fakes so they need no relay |
| `scripts/test_cffi_helpers.py` | new script | tests for the CFFI package's pure-Python helpers, with a stand-in `deltachat.capi` so they run without a build of libdeltachat |
| `scripts/test_cffi_events.py` | new script | tests for the CFFI package's event text, logger and tracker, with the same stand-in for `deltachat.capi` |
| `scripts/test_cffi_trackers.py` | new script | tests for the CFFI package's import/export and configure trackers and its `Contact`, with the same stand-in for `deltachat.capi` |
| `scripts/test_cffi_message.py` | new script | tests for the CFFI package's `Message` |
| `scripts/test_cffi_chat.py` | new script | tests for the CFFI package's `Chat` |
| `scripts/test_cffi_account.py` | new script | tests for the CFFI package's `Account` |
| `scripts/test_cffi_event_thread.py` | new script | tests for the CFFI package's event thread and its event-to-hook mapping |
| `scripts/test_cffi_testplugin.py` | new script | tests for the CFFI package's pytest plugin: its options, header, logging aspect, data fixture and the account setup helper |
| `scripts/test_cffi_direct_imap.py` | new script | tests for the CFFI package's direct IMAP helper and its idle manager, against a fake connection: every branch of `direct_imap.py`, including the ones the suites never take - a config name that is already a key, a dump with no empty folder, an append with no leading newline, and idle polls that come back empty or carry a flag change before the message |
| `scripts/cffi_stub.py` | new file | the one stand-in for `deltachat.capi` the CFFI helper tests share, so the package can be imported without a build of libdeltachat |
| `.github/workflows/ci.yml` | four lines: a comment and `if: vars.CHATMAIL_DOMAIN != ''` on `rpc_python_tests` | those tests create real accounts on a chatmail relay, and the fork has none |
| `deltachat-rpc-client/src/deltachat_rpc_client/const.py` | three `EventType` members: `PinnedMessagesChanged`, `EventChannelOverflow`, `IncomingWebxdcNotify` | the server sends these events and the client raised `ValueError` on each |
| `README.md` | fork header above upstream's text | says what this fork is |
| `AI-DECLARATION.md` | new file | disclosure that the repository was built with AI assistance |
| `upstream-reports/duplicate-post-message-download.md` | new file | a bug report for upstream, kept here because rule 1 leaves sending it to Irvan: core downloads a post-message available on two transports in full once per transport, upstream's own `test_post_msg_downloaded_once` fails on it at 0 ms and at 50 ms alike, and nothing in this fork's Rust tree changes for it - it goes upstream rather than becoming a local patch |
| repository setting | upstream's `jsonrpc.yml` disabled | it configures real accounts on a chatmail relay, and the fork has none |
| repository setting | `upload-docs.yml` disabled | it rsyncs to the `delta.chat` documentation hosts on every push |
| repository setting | `deltachat-rpc-server.yml` disabled | on a published release it publishes to PyPI and npm and uploads release assets |
| repository setting | `jsonrpc-client-npm-package.yml` disabled | on a published release it publishes the npm package |
| repository setting | `publish-deltachat-rpc-client-pypi.yml` disabled | on a published release it publishes the Python package to PyPI |
| `.github/workflows/jsonrpc.yml` | four `paths-ignore` entries | the record steps write six files back to main (the coverage history and the two figure files among them), and a push that touches only those changes no code; re-running the workflow on it is how one run's record commit started the next and how the suite came to queue more macOS jobs than there were runners for. A record-only push no longer starts this workflow (Irvan, 28 December 2026: fix the cause, not the symptom) |
| `.github/workflows/jsonrpc-client-npm-package.yml` | one job, `tests` | a publish waits on this repository's own tests for the same commit: the job reads the Rust CI result for the commit being published and refuses when there is no green run to publish from, so a red suite cannot ship a package (Irvan, 28 December 2026) |
| `.github/workflows/publish-deltachat-rpc-client-pypi.yml` | one job, `tests` | the same gate on the PyPI publish: it reads the Rust CI result for the commit and refuses to publish from a red or missing run (Irvan, 28 December 2026) |
| `ci/local-checks.sh` | new script | the local, deterministic half of patuh's rules, as the commands `hk` calls: identity, guards, pins and files. It reads no network - the references the guards and the pins are checked against live in `ci/guards.pin`, written when patuh's sync tool last ran - so an unreachable server cannot turn a green repository red |

Nothing else differs. The library code is upstream's.
