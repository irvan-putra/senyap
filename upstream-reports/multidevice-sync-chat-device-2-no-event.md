# The second device downloads the sync message and reports nothing

`test_multidevice_sync_chat` archives a chat on the first device and waits for
`CHATLIST_ITEM_CHANGED` on the second. The message is delivered, both devices
download it, nothing is deleted, and the second device still never emits the
event. The wait has no timeout of its own, so it runs to the harness limit.

Evidence: the relay's own log of a narrowed run of that one test, run
52475843571 at 353668c9, kept whole in
[logs/2026-12-29-multidevice-sync-chat-52475843571.txt](logs/2026-12-29-multidevice-sync-chat-52475843571.txt).
218 lines, the whole run, not a tail.

## What the log shows

The two devices are connections 005 and 006 on the same account. The message the
first device sends to its own address is delivered to that account's INBOX:

    SMTP << RCPT TO:<74nhjih2x@_relay.test>
    DELIVER 74nhjih2x@_relay.test watchers 2

Both devices are told, and both fetch the headers:

    IMAP[005] >> * 1 EXISTS
    IMAP[006] >> * 1 EXISTS
    IMAP[005] << A0005 UID FETCH 1:500 (... HEADER.FIELDS ...)
    IMAP[006] << A0005 UID FETCH 1:500 (... HEADER.FIELDS ...)

The first device recognises the message as one it already has and marks it seen
without downloading it again, which is what the sending side does with its own
copy:

    IMAP[005] << A0006 UID STORE 1 +FLAGS (\Seen)
    IMAP[006] >> * 1 FETCH (UID 1 FLAGS (\Seen))

The second device downloads the whole message:

    IMAP[006] << A0006 UID FETCH 1 (FLAGS BODY.PEEK[])

and then goes back to idling. There is no `EXPUNGE` in the run, no `STORE
\Deleted` on that mailbox, and the message is still in the INBOX at the end: the
count stays at 1 for the rest of the log.

## What this rules out

- The relay telling only one watcher. Both are told, and the log names both.
- A fetch-and-expunge race taking the single copy. Nobody expunged it, and it is
  still there.
- The message never being sent. It was submitted, delivered and downloaded.
- The IDLE busy loop hiding the window. That was real and is fixed separately
  (the same test's previous narrowed run counted 492 announcements of an
  unchanged `* 1 EXISTS` and 981 IDLE commands in 120 seconds; this run is 16
  IDLE and 12 EXISTS), and the failure is unchanged by the fix.

## Why this is upstream's and not the fork's

The relay is out of the picture once the message is in the mailbox, and the code
that turns a downloaded multi-device sync message into events is upstream's,
verbatim: the divergence table in AGENTS.md has no row for `src/sync.rs`,
`src/chat.rs`, `src/config.rs`, `src/contact.rs`, `src/imap.rs` or
`src/scheduler.rs`, and the README says the library code itself is unchanged.
The only core-side divergence anywhere is four diagnostic `info!` lines in
`src/download.rs`, which print and do nothing else.

So a message that arrives with the sync payload, is parsed by upstream's code,
and produces no `CHATLIST_ITEM_CHANGED` is a fault in that code, not in the
harness. Nothing here is worth widening a wait over.

## What would confirm it

One run with the server's own log kept. The client already supports it:
`DELTACHAT_RPC_SERVER_STDERR` names a file and the server writes its log there
instead of to a pipe (see the divergence table, `deltachat_rpc_client/rpc.py`).
The lines that decide it are core's own:

- `executing N sync item(s)` (`src/sync.rs:311`), which says the downloaded
  message was recognised as a sync message and how many items it carried;
- any `Ignored unknown sync item` (`src/sync.rs:333`), which would say the
  payload did not parse;
- nothing at all from `src/sync.rs`, which would say the message was not
  recognised as a sync message in the first place.

With that line, the question becomes which of the three it is, and all three are
upstream's to answer.

## The rest of the family

Six other tests time out on the same carrier: a `SyncData` item, queued on one
device and delivered to the other as a self-addressed message by
`send_sync_msg`. The trace above is for the one that fails most; the others wait
for different events off the same message. Rates are from the 18 recorded
full-suite runs to 2026-12-29.

| test | event the second device waits for | failed |
| --- | --- | --- |
| `test_multidevice_sync_chat` | `CHATLIST_ITEM_CHANGED` after archive, pin and mute | 16 of 18 |
| `test_no_old_msg_is_fresh` | `MSGS_NOTICED` after the second device sends | 7 of 18 |
| `test_rename_synchronization` | `CONTACTS_CHANGED` after a rename on the first device | 5 of 18 |
| `test_selfavatar_sync` | `SELFAVATAR_CHANGED` after `selfavatar` is set | 3 of 18 |
| `test_markseen_contact_request` | `MSGS_NOTICED` after the first device marks a message seen | 2 of 18 |
| `test_transport_synchronization` | `TRANSPORTS_MODIFIED` after a transport is added or removed | 2 of 18 |

Only the first has a trace. The others are on the list because the event each
waits for cannot be produced on the second device by anything but a sync message
from the first: the change is made on the first device and the second is a clone
of the same account. That is the same argument that was settled with the trace
for the first one, not a second measurement.

`test_transport_synchronization` has a second hang point of its own, and it is
not the sync path at all. After each transport change it waits for an INFO event
whose text contains "scheduler is running":

    def wait_for_io_started(ac):
        while True:
            ev = ac.wait_for_event(EventType.INFO)
            if "scheduler is running" in ev.msg:
                return

Core emits that line once per io start (`src/scheduler.rs:774`, at the end of
`Scheduler::new`), and `Account.wait_for_event(event_type)` returns only events
of the kind it was asked for and drops every other one
(`deltachat_rpc_client/account.py:36-39`). The test calls `wait_transports(...)`
and then `wait_for_io_started(...)` (`test_multitransport.py:186-188`, and again
at `199-202`): if the io restart's INFO line is queued while `wait_transports`
is still looping, `wait_transports` throws it away, and `wait_for_io_started`
then waits for a restart that has already happened. A local relay that answers
instantly makes that ordering more likely, not less.

That is upstream's test assuming an order the events do not promise, and it is
the same on their relay: nothing in this relay is involved in when the scheduler
starts or in which events a waiting client discards. Our harness exposes the
race, it does not cause it. It is not fixed here because the fix is in their
test.

`test_one_account_send_bcc_setting` is the seventh of the family in the failure
list and is a different cause again: it waits for an INFO line with a hardcoded
UID in it. It is recorded in the `FLAKY` list in
`scripts/test_known_upstream_failures.py` with its own reason.
