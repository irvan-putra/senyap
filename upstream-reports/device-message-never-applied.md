# A device message reaches the second device and is never applied

Upstream core at `5b225464b` (`chore: update rPGP from 0.22.0 to 0.22.1`), the commit this fork's
`main` is merged from. The Rust tree is unmodified here: every path this fork adds or changes is
listed in [AGENTS.md](../AGENTS.md), and none of them is under `src/`.

## What happens

Three multi-device tests time out waiting for a chat to appear on the second device:

```
test_chatlist_events.py::test_multidevice_sync_chat
test_cross_core.py::test_upgrade_keeps_unencrypted_msgs_on_server
test_something.py::{test_markseen_contact_request,test_no_old_msg_is_fresh,test_rename_synchronization}
```

`test_multidevice_sync_chat` archives a chat on Alice's first device and then waits on
`wait_for_chatlist_specific_item(alice_second_device, ...)` at
`deltachat-rpc-client/tests/test_chatlist_events.py:207`. The chat never arrives; the wait runs
out rather than any assertion on a value failing. Pinning and muting hang the same way at lines
212 and 217.

## What is not the cause

The transport works. In the same run the server log shows the device message delivered to the
second device's address, the watchers notified, and the clone finishing:

```
DELIVER 9vhva06cj@_relay.test watchers 2
src/imex/transfer.rs:324: Backup transfer finished successfully.
```

The relay answers IMAP METADATA honestly since `0ae281026`, and the second device's clone of the
first device's message log succeeds. So the message is fetched.

## What the server says

The suite step now greps the server's stderr for the two warnings in core's sync-items branch
(`src/receive_imf.rs:650-661`) instead of tailing it. Narrowed run
[52420186897](https://github.com/irvan-putra/senyap/actions/runs/52420186897), three modules,
head `bf265d94f`:

```
server lines about sync items or device messages: 0
none: the message never reached the branch that drops it, or the server did not log it
```

Zero lines in the whole file, not a truncated tail: neither `Sync items are not encrypted.` nor
`Sync items not sent by self.` was logged once across the run.

## What that leaves

Core drops a device message in exactly two places, both inside
`if let Some(ref sync_items) = mime_parser.sync_items`:

- encrypted but not from self: `Sync items not sent by self.`
- from self but not encrypted: `Sync items are not encrypted.`

Neither fired, and the branch is not conditional on anything else, so `mime_parser.sync_items` was
`None`: the message was parsed and did not look like a sync message to the receiving device. The
failure is upstream of the drop, in the receive path that decides what a message carries, not in
the branch that refuses it and not in this fork's test harness.

## What would settle it further

The parser's own view of the message on the second device, which the RPC surface does not expose:
the MIME structure the second device downloaded, and whether its `Message` part is named as
`mime_parser` expects (`SyncItems`/`devicemsg`). A debug build logging `mime_parser.sync_items` and
`mime_parser.parts` for the received device message would name the field that does not match.
