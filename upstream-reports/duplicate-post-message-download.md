# A post-message available on two transports is downloaded in full twice

Upstream core at `5b225464b` (`chore: update rPGP from 0.22.0 to 0.22.1`), the commit this fork's
`main` is merged from. The Rust tree is unmodified here: every path this fork adds or changes is
listed in [AGENTS.md](../AGENTS.md), and none of them is under `src/`.

## What happens

`deltachat-rpc-client/tests/test_multitransport.py::test_post_msg_downloaded_once` fails on its
own assertion at line 429:

```
assert downloads == 1
E   assert 2 == 1
```

The test counts the INFO events that say `Downloading message <folder>/<uid> fully...`. There are
two of them for one message the user asked to download once: each transport fetches the
post-message in full from its own copy.

## How to see it

The test as it stands, unmodified: an account with a second transport added from a QR, a
`download_limit` of 163840, and a post-message of 163841 bytes, so the message is over the limit
and is downloaded on demand rather than during the fetch. One `download_full_message` call. The
failure comes in about two seconds.

## It is not a race against relay latency

A per-recipient delay of 50 ms between the two copies of the message changes nothing. Three runs
at 0 ms and one at 50 ms, and the same assertion each time:

| run | head | delay per recipient | `test_multitransport.py` | `test_post_msg_downloaded_once` |
| --- | --- | --- | --- | --- |
| 52063524391 | `a43955c` | 0 ms | 110.6 s, 1 of 19 failed | failed in 1.866 s, `assert 2 == 1` |
| 52073488789 | `7df14b3` | 0 ms | 82.5 s, 1 of 19 failed | failed in 2.006 s, `assert 2 == 1` |
| 52073492867 | `7df14b3` | 50 ms | 109.4 s, 1 of 19 failed | failed in 1.827 s, `assert 2 == 1` |

## What the code does, as far as reading it goes

Read, not observed: I did not watch the interleaving, and the shape below is what the code allows
rather than something I have caught in the act.

- `MsgId::download_full` (`src/download.rs:63`) sets the message to `InProgress` and inserts one
  row into `download`, keyed on `rfc724_mid`, which is that table's `PRIMARY KEY`
  (`src/sql/migrations.rs:2307`).
- `download_msgs` (`src/download.rs:273`) walks that table, takes `fetch_msgs_mutex` per mid
  (`:283`), re-checks that the row is still there, fetches, and deletes the row (`:306`).
- `download_known_post_messages_without_pre_message` (`:346`) skips a mid whose message already
  exists (`:363`).
- The prefetch in `src/imap.rs` is the other way in: a post-message over the limit goes to
  `download_later` (`:674`), and the same prefetch then inserts it with
  `INSERT OR IGNORE INTO download (rfc724_mid, msg_id) VALUES (?,0)` (`:780`). That insert is not
  under `fetch_msgs_mutex`, and the decision above it (`prefetch_should_download`, `:1553`, which
  asks `rfc724_mid_fetch_tried`, `src/message.rs:2199`) is a read of the message's state taken
  earlier in the same prefetch.

So a transport that queued the message before the other transport's fetch finished can put the row
back after that fetch deleted it, and its own `download_msgs` then finds a row and downloads the
same message a second time. A log line in `download_msgs` when it takes the lock would confirm
that in one run, or kill it.

If that is the shape, closing it is either re-reading the message's download state inside the
lock, before the fetch, or inserting the row under the lock the downloader takes.

## Provenance

Found by running upstream's Python suite, unmodified, in this fork's CI against a local fake relay
(`scripts/fake_relay.py`). The report above does not lean on that relay: it is upstream's own
test, its own assertion and its own INFO events, and the two-transport setup is the one the test
builds itself.

It goes upstream rather than into this fork. No line of the fork's Rust tree changes for it, and
AGENTS.md rule 1 is that no agent contacts upstream, so whether this is sent, and where, is
Irvan's call.
