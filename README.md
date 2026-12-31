# senyap

A fork of [chatmail/core](https://github.com/chatmail/core), the Delta Chat core library.

Beyond CI the only change is in the Python client: `PinnedMessagesChanged`, `EventChannelOverflow` and `IncomingWebxdcNotify` are event types the server sends and upstream's client raises `ValueError` on, so this fork adds them. Everything else is CI: the [build-rpc-server workflow](.github/workflows/build-rpc-server.yml) builds the `deltachat-rpc-server` static Linux x64 binary (musl, static-pie) on demand and uploads it to a release, the [coverage workflow](.github/workflows/coverage.yml) runs the workspace tests under `cargo-llvm-cov` and reports line and branch coverage of upstream's code, the [fork coverage workflow](.github/workflows/fork-coverage.yml) gates every tracked Python file that is not a test file, Delta Chat's client included, at 100 on statements, branches, functions and lines, the [event-types workflow](.github/workflows/event-types.yml) fails when the Python client's `EventType` and the server's event definitions drift apart, and one condition added to upstream's `ci.yml` skips the JSON-RPC Python tests, which configure real accounts on a chatmail relay and have no relay of their own here. Set the `CHATMAIL_DOMAIN` repository variable to run them again. Upstream's own `jsonrpc.yml` workflow is disabled in this fork for the same reason, as are the four upstream workflows that reach outside the repository: `upload-docs.yml`, which deploys to the `delta.chat` documentation hosts, and the three publish workflows, `deltachat-rpc-server.yml`, `jsonrpc-client-npm-package.yml` and `publish-deltachat-rpc-client-pypi.yml`, which publish upstream's packages to PyPI and npm when a release is published. The library code itself is unchanged from upstream. [AGENTS.md](AGENTS.md) has the rules for working here and the full list of divergences. For documentation, issues and development, see the upstream project.

**Nothing goes upstream.** This fork never contacts [chatmail/core](https://github.com/chatmail/core): no issue, no pull request, no email, no comment, not to report a bug, offer a fix or ask a question. Sending anything upstream at all is Irvan's decision, not an agent's. [AGENTS.md](AGENTS.md) carries the rule in full.

The added workflows were built with AI assistance (Instinct and others). Not everything has been reviewed by Irvan.

The original upstream README follows below.

---

<p align="center">
<img alt="Chatmail logo" src="https://github.com/user-attachments/assets/25742da7-a837-48cd-a503-b303af55f10d" width="300" style="float:middle;" />
</p>

<p align="center">
  <a href="https://github.com/chatmail/core/actions/workflows/ci.yml">
    <img alt="Rust CI" src="https://github.com/chatmail/core/actions/workflows/ci.yml/badge.svg">
  </a>
  <a href="https://deps.rs/repo/github/chatmail/core">
    <img alt="dependency status" src="https://deps.rs/repo/github/chatmail/core/status.svg">
  </a>
</p>

The chatmail core library implements low-level network and encryption protocols, 
integrated by many chat bots and higher level applications, 
allowing to securely participate in the globally scaled e-mail server network. 
We provide reproducibly-built `deltachat-rpc-server` static binaries
that offer a stdio-based high-level JSON-RPC API for instant messaging purposes. 

The following protocols are handled without requiring API users to know much about them: 

- secure TLS setup with DNS caching and shadowsocks/proxy support 

- robust [SMTP](https://github.com/chatmail/async-smtp) 
  and [IMAP](https://github.com/chatmail/async-imap) handling

- safe and interoperable [MIME parsing](https://github.com/staktrace/mailparse) 
  and [MIME building](https://github.com/stalwartlabs/mail-builder). 

- security-audited end-to-end encryption with [rPGP](https://github.com/rpgp/rpgp)
  and [Autocrypt and SecureJoin protocols](https://securejoin.rtfd.io)

- ephemeral [Peer-to-Peer networking using Iroh](https://iroh.computer) for multi-device setup and
  [webxdc realtime data](https://delta.chat/en/2024-11-20-webxdc-realtime). 

- a simulation- and real-world tested [P2P group membership
  protocol without requiring server state](https://github.com/chatmail/models/tree/main/group-membership). 


## Installing Rust and Cargo

To download and install the official compiler for the Rust programming language, and the Cargo package manager, run the command in your user environment:

```
$ curl https://sh.rustup.rs -sSf | sh
```

> On Windows, you may need to also install **Perl** to be able to compile deltachat-core.

## Using the CLI client

Compile and run the command line utility, using `cargo`:

```
$ cargo run --locked -p deltachat-repl -- ~/profile-db
```
where ~/profile-db is the database file. The utility will create it if it does not exist.

Optionally, install `deltachat-repl` binary with
```
$ cargo install --locked --path deltachat-repl/
```
and run as
```
$ deltachat-repl ~/profile-db
```

Set display name for the profile and add transports:

```
Chatmail is awaiting your commands.
> set displayname Alice
> init
```

Connect:

```
> connect
```

Export your public key to a vCard file:

```
> make-vcard my.vcard 1
```

Create contacts by address or vCard file:

```
> addcontact yourfriends@email.org
> import-vcard key-contact.vcard
```

List contacts:

```
> listcontacts
Contact#Contact#11: key-contact@email.org <key-contact@email.org>
Contact#Contact#Self: Me √ <your@email.org>
2 key contacts.
Contact#Contact#10: yourfriends@email.org <yourfriends@email.org>
1 address contacts.
```

Create a chat with your friend and send a message:

```
> createchat 10
Single#Chat#12 created successfully.
> chat 12
Selecting chat Chat#12
Single#Chat#12: yourfriends@email.org [yourfriends@email.org] Icon: profile-db-blobs/4138c52e5bc1c576cda7dd44d088c07.png
0 messages.
81.252µs to create this list, 123.625µs to mark all messages as noticed.
> send hi
```

List messages when inside a chat:

```
> chat
```

For more commands type:

```
> help
```

## Installing libdeltachat system wide

```
$ git clone https://github.com/chatmail/core.git
$ cd deltachat-core-rust
$ cmake -B build . -DCMAKE_INSTALL_PREFIX=/usr
$ cmake --build build
$ sudo cmake --install build
```

## Development

```sh
# run tests
$ cargo test --all
# build c-ffi
$ cargo build -p deltachat_ffi --release
```

## Debugging environment variables 

- `DCC_MIME_DEBUG`: if set outgoing and incoming message will be printed 

- `RUST_LOG=async_imap=trace,async_smtp=trace`: enable IMAP and
SMTP tracing in addition to info messages.

### Expensive tests

Some tests are expensive and marked with `#[ignore]`, to run these
use the `--ignored` argument to the test binary (not to cargo itself):
```sh
$ cargo test -- --ignored
```

### Fuzzing

Install [`cargo-bolero`](https://github.com/camshaft/bolero) with
```sh
$ cargo install --locked cargo-bolero
```

Run fuzzing tests with
```sh
$ cd fuzz
$ cargo bolero test fuzz_mailparse -s NONE
```

Corpus is created at `fuzz/fuzz_targets/corpus`,
you can add initial inputs there.
For `fuzz_mailparse` target corpus can be populated with
`../test-data/message/*.eml`.

## Features

- `vendored`: When using Openssl for TLS, this bundles a vendored version.

## Language bindings and frontend projects

Language bindings are available for:

- **C** \[[📂 source](./deltachat-ffi) | [📚 docs](https://c.delta.chat)\]
   - -> libdeltachat is going to be deprecated and only exists because Android, iOS and Ubuntu Touch are still using it. If you build a new project, then please use the jsonrpc api instead.
- **JS**: \[[📂 source](./deltachat-rpc-client) | [📦 npm](https://www.npmjs.com/package/@deltachat/jsonrpc-client) | [📚 docs](https://js.jsonrpc.delta.chat/)\]
- **Python** \[[📂 source](./python) | [📦 pypi](https://pypi.org/project/deltachat) | [📚 docs](https://py.delta.chat)\]
- **Go** \[[📂 source](https://github.com/deltachat/deltachat-rpc-client-go/)\]
- **Java** and **Swift** (contained in the Android/iOS repos)

The following "frontend" projects make use of the Rust-library
or its language bindings:

- [Android](https://github.com/deltachat/deltachat-android)
- [iOS](https://github.com/deltachat/deltachat-ios)
- [Desktop](https://github.com/deltachat/deltachat-desktop)
- [Pidgin](https://code.ur.gs/lupine/purple-plugin-delta/)
- [Telepathy](https://code.ur.gs/lupine/telepathy-padfoot/)
- [Ubuntu Touch](https://codeberg.org/lk108/deltatouch)
- several **Bots**

The work on this repository is tracked in its [issues](https://github.com/irvan-putra/senyap/issues).

## Roadmap

Open work, grouped by area. Each line is one issue and the issue holds the detail.

**The relay**

- [The relay test waits for a mailbox state the relay no longer holds](https://github.com/irvan-putra/senyap/issues/6)
- [The relay measurements stop at the first failing script](https://github.com/irvan-putra/senyap/issues/9)
- [The relay advertises IMAP METADATA and then refuses it, and publishes no iroh relay](https://github.com/irvan-putra/senyap/issues/13)
- [The relay adds a message on APPEND and tells nobody, so an idling client waits out its timeout](https://github.com/irvan-putra/senyap/issues/14)

**Coverage and the fork's own suite**

- [Coverage gate: every Python file at 100, and the work to close it](https://github.com/irvan-putra/senyap/issues/2)
- [Mutation testing: cargo-mutants, the gate and the first measurement](https://github.com/irvan-putra/senyap/issues/4)
- [Rust coverage is red on every head: its own gate test fails, so nothing is measured and nothing is recorded](https://github.com/irvan-putra/senyap/issues/5)
- [The divergence table is behind the tree: four paths differ from upstream with no row](https://github.com/irvan-putra/senyap/issues/7)
- [The attachment memory figures are printed but never recorded](https://github.com/irvan-putra/senyap/issues/8)
- [The server's stderr could not be read when it went to a file](https://github.com/irvan-putra/senyap/issues/11)
- [A narrowed run skipped the fork's own suite, and reported nothing about the tests it does run](https://github.com/irvan-putra/senyap/issues/12)

**Release**

- [Android arm64 wheel of deltachat-rpc-server, published on a release with its hash](https://github.com/irvan-putra/senyap/issues/3)
