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
`None` for the messages this test exchanges.

`sync_items` is set in one place only, `do_add_single_file_part`
(`src/mimeparser.rs:1489`): a part whose filename is exactly `multi-device-sync.json`, on a device
where `Config::SyncMsgs` is set, parsed by `parse_sync_items`. An absent part, a device with sync
disabled, and unparsable JSON all end the same way, and only the last of the three logs anything
(`failed to parse sync data`). On the sending side a device message is built only when
`should_send_sync_msgs` holds (`src/config.rs:590`: `SyncMsgs`, `BccSelf`, not a bot).

## What the fork's own probe answers

`scripts/test_multidevice_sync.py`, in the same job step against the same relay, passes all three
of its measurements (`Ran 3 tests in 4.700s`, `OK`). It asserts that after a clone both devices
have `sync_msgs` and `bcc_self` set, waits until both are idling at the relay, renames
`displayname` on the first device, and requires both that the relay's delivery count for the shared
address rises and that the second device reads the new name.

So device messages do travel over this relay and are parsed and executed there: the gate, the file
part and the encryption path all work for a config item. What is unproven is narrower - whether a
chat action becomes a sync item at all. `Chat::sync` (`src/chat.rs:2022`) asks `get_sync_id` for an
identifier, and a 1:1 chat yields `ContactFingerprint` or `ContactAddr` while a group needs a
`grpid` or a parent message's headers; when none of that is available it logs
`No good message identifying the chat found.` and sends nothing.

## What would settle it further

Two candidates remain, and they are told apart by lines core already logs, without a build:

- `No good message identifying the chat found.` - the action never became a sync item.
- `executing N sync item(s)` - an item was received and run, so the missing piece is the chatlist
  event the test waits for rather than the message.
- `failed to parse sync data` / `Ignored unknown sync item` - the part arrived but did not survive
  the parser.

Widening the diagnostic's grep from the two drop warnings to those four lines answers which. If two
candidates survive that, a temporary debug build logging `mime_parser.sync_items` and
`mime_parser.parts` on the receiving side names the field.
