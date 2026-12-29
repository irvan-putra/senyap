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
