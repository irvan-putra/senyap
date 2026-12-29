"""A local stand-in for a chatmail relay, so the client can be tested offline.

Upstream's Python suite needs a real relay: it configures accounts on a chatmail
server and sends mail through it. The fork's rule is that nothing loads someone
else's infrastructure, so this file is the relay instead: IMAP over TLS, SMTP
submission over TLS, and an in-memory mail store that both share. Accounts are
created on first login, the way a chatmail relay creates them, so a test can pick
any address on the local domain.

It is a test fixture, not a mail server. It speaks the subset of IMAP4rev1 and
SMTP submission that the client uses, on ports it picks itself, with a
self-signed certificate it generates, and it holds everything in memory: no
state outlives the test, and nothing leaves the loopback interface.

    relay = Relay()
    relay.start()
    addr, password = relay.new_account()
    ...
    relay.stop()
"""

import base64
import json
import os
import re
import time
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
from email import message_from_bytes
from email.utils import parsedate_to_datetime

CRLF = b"\r\n"
SEEN = "\\Seen"

# A chatmail relay creates an address at its first login, with the password given
# then: "Chatmail addresses are automatically created at first login, after which
# the initially specified password is required for sending and receiving messages
# through them" (https://chatmail.at/doc/relay/getting_started.html). What it will
# not do is create one for a login it cannot accept, and upstream's suite depends on
# both halves of that.
MIN_PASSWORD_LENGTH = 8


class Message:
    """One message in a mailbox."""

    def __init__(self, uid: int, raw: bytes, flags=None) -> None:
        self.uid = uid
        self.raw = raw
        self.flags = set(flags or ())
        self.internal_date = time.gmtime()

    def size(self) -> int:
        return len(self.raw)


class Mailbox:
    """One folder of one account."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.messages: list[Message] = []
        self.uidnext = 1
        self.uidvalidity = 1
        self.read_only = False

    def add(self, raw: bytes, flags=None) -> Message:
        message = Message(self.uidnext, raw, flags)
        self.uidnext += 1
        self.messages.append(message)
        return message

class Account:
    def __init__(self, address: str, password: str) -> None:
        self.address = address
        self.password = password
        self.mailboxes: dict[str, Mailbox] = {"INBOX": Mailbox("INBOX")}

    def mailbox(self, name: str) -> Mailbox:
        name = name.strip('"')
        if name.upper() == "INBOX":
            name = "INBOX"
        return self.mailboxes.setdefault(name, Mailbox(name))


class Store:
    """Every account and mailbox the relay holds, shared by IMAP and SMTP."""

    def __init__(self, domain: str = "localhost") -> None:
        self.domain = domain
        self.accounts: dict[str, Account] = {}
        # What the relay can honestly say about itself, as chatmail publishes it on
        # the shared mailbox: `admin` says whether only an admin may create an
        # account, and `comment` is the sentence the account endpoint shows. The
        # keys this relay has no value for - `vendor/deltachat/irohrelay` and
        # `vendor/deltachat/turn` - are absent rather than empty, which is the
        # honest answer: this relay publishes no iroh relay and no TURN server, and
        # a client that reads an absent entry knows that rather than being told the
        # command is unsupported (2026-12-29).
        self.metadata: dict[str, str] = {
            "/shared/admin": "false",
            "/shared/comment": "a local fake relay for tests",
        }
        self.lock = threading.RLock()
        self.watchers: dict[str, list] = {}
        self.deliveries: dict[str, int] = {}
        # Every message the relay accepted, in the order it accepted them, with the
        # envelope recipient and the bytes as they arrived. A mailbox is not a record
        # of delivery: a chatmail client fetches and deletes, so a message can be
        # gone from the INBOX before anything looks, and a test that waits for it
        # there is waiting for a state the relay does not promise to hold. This is
        # the state it does hold, because it is what the relay did.
        self.accepted: list[tuple[str, bytes]] = []

    def watch(self, address: str, handler) -> None:
        """Register a connection that wants to hear about new mail."""
        with self.lock:
            self.watchers.setdefault(address, []).append(handler)

    def unwatch(self, address: str, handler) -> None:
        """Forget a connection whose session is over.

        The list used to only ever grow, so every session that had ever logged
        in for an account stayed in it and was written to for the life of the
        relay: the write failed, the failure was swallowed, and the log counted
        it as a delivery. A real server drops the session, and a client that is
        told about mail through a socket that is gone never learns there is any.
        """
        with self.lock:
            handlers = self.watchers.get(address, [])
            handlers[:] = [watcher for watcher in handlers if watcher is not handler]

    def announce(self, address: str, mailbox, kind: str, message=None, skip=None) -> None:
        """Tell an address's connections about a change inside a mailbox.

        Delivery has always done this, and only delivery did: a message that
        arrives by COPY or MOVE, or a flag that changes, is the same news to a
        client, and a client that is not told waits for it. A real server sends
        these unsolicited responses to every connection that has the mailbox
        open, so a fake one has to as well or every test written against it
        learns the wrong thing about what the server reports.
        """
        with self.lock:
            handlers = list(self.watchers.get(address, ()))
        for handler in handlers:
            if handler is skip:
                continue
            handler.announce(mailbox, kind, message)

    def idling(self, address: str) -> int:
        """How many of an address's connections are sitting in IDLE right now."""
        with self.lock:
            return sum(1 for handler in self.watchers.get(address, ()) if handler.idling)

    def account(self, address: str, password: str = "") -> Account:
        """The account for an address, created if the relay has not seen it.

        The password is only used when the account is created: an existing
        account keeps its own, so nothing here can reset one.
        """
        with self.lock:
            if address not in self.accounts:
                self.accounts[address] = Account(address, password)
            return self.accounts[address]

    def login(self, address: str, password: str = "") -> Account | None:
        """The account for these credentials, or None when they are refused.

        An address the relay has not seen is created at this login, which is what
        a chatmail relay does, and what every test that configures successfully
        depends on: core's `dcaccount:<domain>` path generates an address and a
        password itself and logs in with them (`src/autorelay.rs:261`), and never
        asks the account endpoint for one.

        What a relay refuses is a login it could not create an account for, and
        upstream's suite depends on both refusals: `TestOnlineConfigureFails`
        configures a fresh address with the password `123` and with `$` in front
        of the address, and a relay that creates an account for either lets
        core's configure succeed, so the test waits forever for a progress stage
        that a successful configure never reports. Run 52073492867's log ends
        exactly there.

        The lookup ignores case: `test_lowercase_address` configures an existing
        account with its address uppercased, which a real relay accepts.
        """
        with self.lock:
            account = self.accounts.get(address)
            if account is None:
                lowered = address.lower()
                for known, candidate in self.accounts.items():
                    if known.lower() == lowered:
                        account = candidate
                        break
            if account is None:
                if not self.creatable(address, password):
                    return None
                self.accounts[address] = account = Account(address, password)
                return account
            if password and account.password and account.password != password:
                return None
            return account

    def creatable(self, address: str, password: str) -> bool:
        """Whether a first login may create this address.

        Two conditions: a local part that could be somebody's address, and a
        password a relay would keep. `$ci-7pdv5c@_relay.test` fails the first and
        `123` fails the second, which are the two logins `TestOnlineConfigureFails`
        needs refused; everything the client generates for itself passes both.
        """
        local, _, domain = address.partition("@")
        if not local or not domain:
            return False
        if not all(char.isalnum() or char in "._+-" for char in local):
            return False
        return len(password) >= MIN_PASSWORD_LENGTH

    def deliver(self, raw: bytes, recipients=()) -> None:
        """Put a submitted message in each recipient's INBOX.

        The SMTP envelope decides where it goes. Chatmail messages need not carry
        a `To` header the relay could read (the subject and recipients can both be
        encrypted), so the `RCPT TO` list is the address, and headers are only a
        fallback for a submission that arrives without one.
        """
        delay = delivery_delay()
        addresses = {address.strip().strip("<>") for address in recipients if "@" in address}
        if not addresses:
            parsed = message_from_bytes(raw)
            for header in ("To", "Cc", "Bcc"):
                for value in parsed.get_all(header) or []:
                    addresses.update(re.findall(r"[^,\s<>]+@[^,\s<>]+", str(value)))
        for address in addresses:
            # One queue entry per recipient, which is what a real relay has: the
            # two mailboxes of one message do not become visible in the same
            # instant. The delay is applied per recipient for that reason, so an
            # experiment with it separates the deliveries the way a queue does
            # instead of slowing them all down together.
            if delay:
                time.sleep(delay)
            with self.lock:
                if address in self.accounts:
                    self.deliveries[address] = self.deliveries.get(address, 0) + 1
                    self.accepted.append((address, raw))
                    mailbox = self.accounts[address].mailbox("INBOX")
                    mailbox.add(raw)
                    handlers = list(self.watchers.get(address, ()))
                    if os.environ.get("FAKE_RELAY_VERBOSE"):
                        print("DELIVER", address, "watchers", len(handlers), flush=True)
                    for handler in handlers:
                        handler.notify_exists(mailbox)


def delivery_delay() -> float:
    """Seconds a delivery waits before the message becomes visible.

    Off unless `FAKE_RELAY_DELAY_MS` is set. It exists to tell a test that
    assumes a relay with latency from code that is wrong: some upstream tests
    arrange for two copies of one message to be waiting and expect core to
    download only one, and a relay that answers instantly puts both copies in
    front of core at the same moment. It is a knob for an experiment, never
    something to switch on so that a test passes.
    """
    return float(os.environ.get("FAKE_RELAY_DELAY_MS", "0")) / 1000.0


def start_tls(handler, reply: bytes) -> None:
    """Send the go-ahead and turn the connection into TLS mid-stream.

    STARTTLS is the same socket before and after: the plaintext greeting and the
    command that asks for TLS are already read, then everything after them is
    wrapped. `rfile` and `wfile` are made again over the wrapped socket, because
    the buffered ones the handler was given read the raw stream.

    No client may send anything between its STARTTLS command and the handshake
    (RFC 2595, RFC 3207), so nothing buffered is lost by dropping them.
    """
    handler.send(reply)
    handler.request = handler.server.relay.context.wrap_socket(handler.request, server_side=True)
    handler.connection = handler.request
    handler.rfile = handler.request.makefile("rb")
    handler.wfile = handler.request.makefile("wb")
    handler.tls = True


class ImapHandler(socketserver.StreamRequestHandler):
    """One IMAP connection."""

    def log(self, direction: str, text: str) -> None:
        """Print one line of the conversation, tagged with this connection.

        A test with two devices opens several connections at once, and without
        the tag their commands are one interleaved stream that cannot be read.
        """
        if os.environ.get("FAKE_RELAY_VERBOSE"):
            who = getattr(self, "tag", "?")
            account = self.account.address if getattr(self, "account", None) else "-"
            print(f"IMAP[{who} {account}] {direction} {text}", flush=True)

    def handle(self) -> None:
        self.account = None
        self.selected = None
        self.idling = False
        self.idle_tag = ""
        # The mailbox count this session has been told and can be assumed to
        # have seen. An EXISTS that arrives between commands is written to a
        # client that may not be reading for the wait that follows (async-imap's
        # `init` hands it to its unilateral handler), so a count announced while
        # the session was not idling is not counted here and is repeated once
        # when the session starts to idle. A count announced during the wait is
        # counted, which is what keeps an idle session from being told the same
        # number again on every re-entry.
        self.told_exists = 0
        # One lock per connection: a delivery notifies this connection from the
        # SMTP thread while the IMAP thread may be writing, and two threads
        # writing one TLS socket corrupt the stream (bad record mac).
        self.write_lock = threading.Lock()
        # A connection that arrived on the STARTTLS port is plaintext until the
        # client asks for TLS; one on the TLS port already is.
        self.tls = not getattr(self.server, "starttls", False)
        self.tag = f"{self.server.next_connection():03d}"
        self.send(b"* OK fake relay ready")
        while True:
            line = self.next_line()
            if not line:
                return
            line = line.rstrip(b"\r\n")
            if self.idling and line.upper() == b"DONE":
                self.idling = False
                self.send(f"{self.idle_tag} OK IDLE terminated".encode())
                continue
            try:
                tag, command, rest = self.parse(line)
            except ValueError:
                self.send(b"* BAD malformed command")
                continue
            handler = getattr(self, "do_" + command.lower().replace(".", "_"), None)
            if handler is None:
                self.send(f"{tag} BAD unsupported {command}".encode())
                continue
            handler(tag, rest)

    # -- plumbing -------------------------------------------------------

    def next_line(self) -> bytes:
        """The next line the client sent, or b"" at end of stream."""
        return self.rfile.readline()

    def parse(self, line: bytes):
        self.log("<<", line.decode(errors="replace"))
        parts = line.split(b" ", 2)
        if len(parts) < 2:
            raise ValueError(line)
        tag = parts[0].decode()
        command = parts[1].decode()
        rest = parts[2].decode() if len(parts) > 2 else ""
        return tag, command, rest

    def send(self, line: bytes) -> None:
        self.log(">>", line.decode(errors="replace")[:160])
        with self.write_lock:
            self.wfile.write(line + CRLF)
            self.wfile.flush()

    def send_bytes(self, data: bytes) -> None:
        with self.write_lock:
            self.wfile.write(data)
            self.wfile.flush()

    @property
    def store(self) -> Store:
        return self.server.store

    def require_account(self, tag: str) -> bool:
        if self.account is None:
            self.send(f"{tag} NO not authenticated".encode())
            return False
        return True

    def require_selected(self, tag: str) -> bool:
        if not self.require_account(tag):
            return False
        if self.selected is None:
            self.send(f"{tag} NO no mailbox selected".encode())
            return False
        return True

    # -- commands -------------------------------------------------------

    def do_capability(self, tag: str, rest: str) -> None:
        # STARTTLS is advertised only while the connection is plaintext: core
        # asks for it before it will send a password, and offering it after the
        # handshake would be a lie a client could act on.
        offer = b" STARTTLS" if not self.tls else b""
        self.send(
            b"* CAPABILITY IMAP4rev1 IDLE MOVE UIDPLUS SORT NAMESPACE METADATA "
            b"BINARY UNSELECT" + offer
        )
        self.send(f"{tag} OK CAPABILITY completed".encode())

    def do_starttls(self, tag: str, rest: str) -> None:
        if self.tls:
            self.send(f"{tag} BAD already using TLS".encode())
            return
        start_tls(self, f"{tag} OK begin TLS negotiation".encode())

    def do_noop(self, tag: str, rest: str) -> None:
        self.send(f"{tag} OK NOOP completed".encode())

    def do_id(self, tag: str, rest: str) -> None:
        self.send(b"* ID NIL")
        self.send(f"{tag} OK ID completed".encode())

    def do_namespace(self, tag: str, rest: str) -> None:
        self.send(b'* NAMESPACE (("" "/")) NIL NIL')
        self.send(f"{tag} OK NAMESPACE completed".encode())

    def do_login(self, tag: str, rest: str) -> None:
        try:
            user, password = re.findall(r'"(?:[^"\\]|\\.)*"|\S+', rest)[:2]
        except ValueError:
            self.send(f"{tag} BAD LOGIN needs user and password".encode())
            return
        user = user.strip('"')
        password = password.strip('"')
        self.account = self.store.login(user, password)
        if self.account is None:
            # "Authentication failed" as a real relay writes it, capital and all:
            # core puts the server's text into the configure error it reports,
            # and `test_configure_error_msgs_wrong_pw` reads that text looking for
            # "Authentication". Lowercase here is a wording that no relay sends.
            self.send(f"{tag} NO [AUTHENTICATIONFAILED] Authentication failed".encode())
            return
        self.store.watch(self.account.address, self)
        self.send(f"{tag} OK LOGIN completed".encode())

    def do_logout(self, tag: str, rest: str) -> None:
        self.send(b"* BYE fake relay signing off")
        self.send(f"{tag} OK LOGOUT completed".encode())

    def do_list(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        for name in self.account.mailboxes:
            self.send(f'* LIST (\\HasNoChildren) "/" "{name}"'.encode())
        self.send(f"{tag} OK LIST completed".encode())

    def do_lsub(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        for name in self.account.mailboxes:
            self.send(f'* LSUB () "/" "{name}"'.encode())
        self.send(f"{tag} OK LSUB completed".encode())

    def do_status(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        match = re.match(r'"?([^"\s]+)"?\s+\(([^)]*)\)', rest)
        if not match:
            self.send(f"{tag} BAD STATUS needs a mailbox and items".encode())
            return
        mailbox = self.account.mailbox(match.group(1))
        items = []
        for item in match.group(2).split():
            if item.upper() == "MESSAGES":
                items.append(f"MESSAGES {len(mailbox.messages)}")
            elif item.upper() == "UIDNEXT":
                items.append(f"UIDNEXT {mailbox.uidnext}")
            elif item.upper() == "UIDVALIDITY":
                items.append(f"UIDVALIDITY {mailbox.uidvalidity}")
            elif item.upper() == "UNSEEN":
                unseen = len([message for message in mailbox.messages if SEEN not in message.flags])
                items.append(f"UNSEEN {unseen}")
        self.send(f'* STATUS "{mailbox.name}" ({" ".join(items)})'.encode())
        self.send(f"{tag} OK STATUS completed".encode())

    def do_create(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        self.account.mailbox(rest.strip().strip('"'))
        self.send(f"{tag} OK CREATE completed".encode())

    def do_delete(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        self.account.mailboxes.pop(rest.strip().strip('"'), None)
        self.send(f"{tag} OK DELETE completed".encode())

    def do_subscribe(self, tag: str, rest: str) -> None:
        self.send(f"{tag} OK SUBSCRIBE completed".encode())

    def do_unsubscribe(self, tag: str, rest: str) -> None:
        self.send(f"{tag} OK UNSUBSCRIBE completed".encode())

    def do_select(self, tag: str, rest: str, read_only: bool = False) -> None:
        if not self.require_account(tag):
            return
        self.selected = self.account.mailbox(rest.strip().strip('"'))
        self.selected.read_only = read_only
        self.told_exists = len(self.selected.messages)
        self.send(f"* {len(self.selected.messages)} EXISTS".encode())
        self.send(f"* {len(self.unseen())} RECENT".encode())
        self.send(b"* FLAGS (\\Seen \\Answered \\Flagged \\Deleted \\Draft)")
        self.send(b"* OK [PERMANENTFLAGS (\\Seen \\Answered \\Flagged \\Deleted \\Draft \\*)] writable")
        self.send(f"* OK [UIDVALIDITY {self.selected.uidvalidity}] UIDs valid".encode())
        self.send(f"* OK [UIDNEXT {self.selected.uidnext}] next UID".encode())
        mode = "READ-ONLY" if read_only else "READ-WRITE"
        self.send(f"{tag} OK [{mode}] SELECT completed".encode())

    def do_examine(self, tag: str, rest: str) -> None:
        self.do_select(tag, rest, read_only=True)

    def do_unselect(self, tag: str, rest: str) -> None:
        self.selected = None
        self.send(f"{tag} OK UNSELECT completed".encode())

    def do_close(self, tag: str, rest: str) -> None:
        """Close the mailbox, removing the messages marked for deletion.

        RFC 3501 makes CLOSE an expunge, and a client relies on it: a message it
        marked `\\Deleted` and closed is gone. Leaving it in the mailbox means
        the next SELECT reports it again, and a client that keeps a UID map
        reads the same message twice.
        """
        if self.selected is not None:
            self.selected.messages = [
                m for m in self.selected.messages if "\\Deleted" not in m.flags
            ]
        self.selected = None
        self.send(f"{tag} OK CLOSE completed".encode())

    def unseen(self):
        return [m for m in (self.selected.messages if self.selected else []) if "\\Seen" not in m.flags]

    def fetch_arguments(self, rest: str):
        """The sequence and the items of a FETCH command."""
        parenthesised = re.match(r"(\S+)\s+\((.*)\)\s*$", rest, re.DOTALL)
        if parenthesised:
            return parenthesised.group(1), parenthesised.group(2)
        bare = re.match(r"(\S+)\s+(\S+)", rest, re.DOTALL)
        if bare:
            return bare.group(1), bare.group(2)
        return None, None

    def do_fetch(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        sequence, items = self.fetch_arguments(rest)
        if sequence is None:
            self.send(f"{tag} BAD FETCH needs a sequence and items".encode())
            return
        for message in self.select_messages(sequence):
            self.send_fetch(tag, message, items)
        self.send(f"{tag} OK FETCH completed".encode())

    def do_uid(self, tag: str, rest: str) -> None:
        if not rest:
            self.send(f"{tag} BAD UID needs a command".encode())
            return
        command, _, tail = rest.partition(" ")
        handler = getattr(self, "uid_" + command.lower(), None)
        if handler is None:
            self.send(f"{tag} BAD unsupported UID {command}".encode())
            return
        handler(tag, tail)

    @staticmethod
    def wanted(sequence: str, largest: int) -> set:
        """The numbers an IMAP sequence set names.

        RFC 3501 makes a set comma-separated parts, each a number, `*` for the
        largest one, or a range of two of those in either order. The client
        sends sets like `2,4` and `1:3,5`, and a relay that only understands a
        single number or a single range answers nothing for them: the client
        then reports "Missed UID 2 in the server response" and retries, which
        is what made the same message download twice.
        """
        wanted = set()
        for part in sequence.strip('"').split(","):
            part = part.strip()
            if not part:
                continue
            first, sep, last = part.partition(":")
            try:
                start = largest if first in ("", "*") else int(first)
                end = largest if (sep and last in ("", "*")) else (int(last) if sep else start)
            except ValueError:
                # A set this relay cannot read names nothing, which is what the
                # old single-number parse did with anything unexpected.
                continue
            low, high = (start, end) if start <= end else (end, start)
            wanted.update(range(low, high + 1))
        return wanted

    def select_messages(self, sequence: str):
        # Every caller has already been through require_selected, so there is
        # no mailbox-less case to answer for here.
        wanted = self.wanted(sequence, len(self.selected.messages))
        return [
            message
            for index, message in enumerate(self.selected.messages, 1)
            if index in wanted
        ]

    def uid_messages(self, sequence: str):
        largest = max((m.uid for m in self.selected.messages), default=0)
        wanted = self.wanted(sequence, largest)
        return [m for m in self.selected.messages if m.uid in wanted]

    def send_fetch(self, tag: str, message: Message, items: str, by_uid: bool = False) -> None:
        items_upper = items.upper()
        pieces = []
        if "UID" in items_upper or by_uid:
            pieces.append(f"UID {message.uid}")
        if "FLAGS" in items_upper:
            pieces.append("FLAGS (" + " ".join(sorted(message.flags)) + ")")
        if "RFC822.SIZE" in items_upper:
            pieces.append(f"RFC822.SIZE {message.size()}")
        if "INTERNALDATE" in items_upper:
            pieces.append('INTERNALDATE "01-Jan-2026 00:00:00 +0000"')
        literal = None
        if "HEADER.FIELDS" in items_upper:
            wanted = re.search(r"HEADER\.FIELDS\s*\(([^)]*)\)", items, re.IGNORECASE)
            names = [name.strip() for name in (wanted.group(1).split() if wanted else [])]
            parsed = message_from_bytes(message.raw)
            header_lines = []
            for name in names:
                for value in parsed.get_all(name) or []:
                    header_lines.append(f"{name}: {value}")
            literal = ("\r\n".join(header_lines) + "\r\n\r\n").encode()
            pieces.append("BODY[HEADER.FIELDS (%s)] {%d}" % (" ".join(names), len(literal)))
        elif "BODY.PEEK[]" in items_upper or "BODY[]" in items_upper or re.search(r"RFC822(?!\.)", items_upper):
            literal = message.raw
            if "BODY.PEEK[]" not in items_upper:
                message.flags.add("\\Seen")
            pieces.append("BODY[] {%d}" % len(literal))
        header = f"* {self.selected.messages.index(message) + 1} FETCH ({' '.join(pieces)}"
        if literal is not None:
            self.send_bytes(header.encode() + CRLF + literal + b")" + CRLF)
        else:
            self.send((header + ")").encode())

    def uid_fetch(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        sequence, items = self.fetch_arguments(rest)
        if sequence is None:
            self.send(f"{tag} BAD UID FETCH needs a sequence and items".encode())
            return
        for message in self.uid_messages(sequence):
            self.send_fetch(tag, message, items, by_uid=True)
        self.send(f"{tag} OK UID FETCH completed".encode())

    def do_store(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        match = re.match(r"(\S+)\s+([+-]?FLAGS(?:\.SILENT)?)\s*\(([^)]*)\)", rest, re.IGNORECASE)
        if not match:
            self.send(f"{tag} BAD STORE needs a sequence, a mode and flags".encode())
            return
        sequence, mode, flags = match.group(1), match.group(2).upper(), match.group(3)
        wanted = {flag for flag in flags.split() if flag}
        silent = ".SILENT" in mode
        for message in self.select_messages(sequence):
            if mode.startswith("+"):
                message.flags |= wanted
            elif mode.startswith("-"):
                message.flags -= wanted
            else:
                message.flags = wanted
            if not silent:
                self.send_fetch(tag, message, "FLAGS")
            self.store.announce(self.account.address, self.selected, "flags", message, skip=self)
        self.send(f"{tag} OK STORE completed".encode())

    def uid_store(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        match = re.match(r"(\S+)\s+([+-]?FLAGS(?:\.SILENT)?)\s*\(([^)]*)\)", rest, re.IGNORECASE)
        if not match:
            self.send(f"{tag} BAD UID STORE needs a sequence, a mode and flags".encode())
            return
        sequence, mode, flags = match.group(1), match.group(2).upper(), match.group(3)
        wanted = {flag for flag in flags.split() if flag}
        silent = ".SILENT" in mode
        for message in self.uid_messages(sequence):
            if mode.startswith("+"):
                message.flags |= wanted
            elif mode.startswith("-"):
                message.flags -= wanted
            else:
                message.flags = wanted
            if not silent:
                self.send_fetch(tag, message, "FLAGS")
            self.store.announce(self.account.address, self.selected, "flags", message, skip=self)
        self.send(f"{tag} OK UID STORE completed".encode())

    def do_search(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        found = [str(index + 1) for index, message in enumerate(self.selected.messages)
                 if self.matches(message, rest)]
        self.send(f"* SEARCH {' '.join(found)}".encode())
        self.send(f"{tag} OK SEARCH completed".encode())

    def uid_search(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        found = [str(message.uid) for message in self.selected.messages if self.matches(message, rest)]
        self.send(f"* SEARCH {' '.join(found)}".encode())
        self.send(f"{tag} OK UID SEARCH completed".encode())

    def do_sort(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        found = [str(index + 1) for index, message in enumerate(self.selected.messages)]
        self.send(f"* SORT {' '.join(found)}".encode())
        self.send(f"{tag} OK SORT completed".encode())

    def uid_sort(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        found = [str(message.uid) for message in self.selected.messages]
        self.send(f"* SORT {' '.join(found)}".encode())
        self.send(f"{tag} OK UID SORT completed".encode())

    def matches(self, message: Message, criteria: str) -> bool:
        criteria = criteria.strip()
        if not criteria or criteria.upper() in ("ALL", "UID 1:*"):
            return True
        if "UNSEEN" in criteria.upper():
            return "\\Seen" not in message.flags
        if "SEEN" in criteria.upper():
            return "\\Seen" in message.flags
        header = re.search(r'HEADER\s+(\S+)\s+"?([^"]*)"?', criteria, re.IGNORECASE)
        if header:
            name, value = header.group(1).lower(), header.group(2)
            parsed = message_from_bytes(message.raw)
            return value.lower() in str(parsed.get(name, "")).lower()
        return True

    def do_append(self, tag: str, rest: str) -> None:
        if not self.require_account(tag):
            return
        match = re.match(r'"?([^"\s]+)"?\s+(?:\(([^)]*)\)\s+)?(?:"[^"]*"\s+)?\{(\d+)\}$', rest)
        if not match:
            self.send(f"{tag} BAD APPEND needs a mailbox and a literal".encode())
            return
        mailbox = self.account.mailbox(match.group(1))
        flags = set((match.group(2) or "").split())
        self.send(b"+ go ahead")
        raw = self.rfile.read(int(match.group(3)))
        self.rfile.read(2)
        mailbox.add(raw, flags)
        # A client idling on this mailbox hears about a message that arrives by
        # APPEND the same way it hears about one that arrives by SMTP or MOVE:
        # the server tells it. Without this, a second device idling on the
        # mailbox sits on a stale count until its IDLE cycle ends. The
        # connection that appended is skipped, it knows what it put there.
        self.store.announce(self.account.address, mailbox, "exists", skip=self)
        self.send(f"{tag} OK APPEND completed".encode())

    def do_move(self, tag: str, rest: str) -> None:
        self.move(tag, rest, by_uid=False)

    def uid_move(self, tag: str, rest: str) -> None:
        self.move(tag, rest, by_uid=True)

    def move(self, tag: str, rest: str, by_uid: bool) -> None:
        if not self.require_selected(tag):
            return
        match = re.match(r'(\S+)\s+"?([^"\s]+)"?', rest)
        if not match:
            self.send(f"{tag} BAD MOVE needs a sequence and a mailbox".encode())
            return
        sequence, name = match.group(1), match.group(2)
        source = self.selected
        target = self.account.mailbox(name)
        messages = self.uid_messages(sequence) if by_uid else self.select_messages(sequence)
        moved = []
        for message in messages:
            index = source.messages.index(message) + 1
            moved.append((index, message.uid, target.add(message.raw, set(message.flags)).uid))
        for index, _uid, _new_uid in sorted(moved, reverse=True):
            source.messages.pop(index - 1)
        if moved:
            # RFC 4315: a server that advertises UIDPLUS reports the source and
            # destination UIDs of what it moved, and RFC 6851: a MOVE answers
            # with the EXPUNGE responses for the messages that left the mailbox.
            self.send(
                (
                    "* OK [COPYUID %d %s %s] Moved"
                    % (
                        source.uidvalidity,
                        ",".join(str(uid) for _index, uid, _new in sorted(moved, key=lambda row: row[1])),
                        ",".join(str(new) for _index, _uid, new in sorted(moved, key=lambda row: row[2])),
                    )
                ).encode()
            )
            for index, _uid, _new_uid in sorted(moved, reverse=True):
                self.send(f"* {index} EXPUNGE".encode())
        self.send(f"{tag} OK MOVE completed".encode())
        if target is not source:
            self.store.announce(self.account.address, target, "exists", skip=self)

    def do_copy(self, tag: str, rest: str) -> None:
        self.copy(tag, rest, by_uid=False)

    def uid_copy(self, tag: str, rest: str) -> None:
        self.copy(tag, rest, by_uid=True)

    def copy(self, tag: str, rest: str, by_uid: bool) -> None:
        """Copy messages into another mailbox, leaving the originals where they are."""
        if not self.require_selected(tag):
            return
        match = re.match(r'(\S+)\s+"?([^"\s]+)"?', rest)
        if not match:
            self.send(f"{tag} BAD COPY needs a sequence and a mailbox".encode())
            return
        sequence, name = match.group(1), match.group(2)
        source = self.selected
        target = self.account.mailbox(name)
        messages = self.uid_messages(sequence) if by_uid else self.select_messages(sequence)
        copied = [(message.uid, target.add(message.raw, set(message.flags)).uid) for message in messages]
        if copied:
            self.send(
                (
                    "* OK [COPYUID %d %s %s] Copied"
                    % (
                        source.uidvalidity,
                        ",".join(str(uid) for uid, _new in sorted(copied)),
                        ",".join(str(new) for _uid, new in sorted(copied, key=lambda row: row[1])),
                    )
                ).encode()
            )
        self.send(f"{tag} OK COPY completed".encode())
        self.store.announce(self.account.address, target, "exists", skip=self)

    def do_expunge(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        removed = [
            (index, message)
            for index, message in enumerate(self.selected.messages, 1)
            if "\\Deleted" in message.flags
        ]
        for _index, message in removed:
            self.selected.messages.remove(message)
        # RFC 3501 7.4.1: one untagged response per message removed, and the
        # numbers are the ones the client still holds, so they go out highest
        # first or every number after the first one has already shifted.
        for index, _message in sorted(removed, reverse=True):
            self.send(f"* {index} EXPUNGE".encode())
        self.send(f"{tag} OK EXPUNGE completed".encode())

    def do_getmetadata(self, tag: str, rest: str) -> None:
        """Answer the shared entries this relay holds, and leave the rest absent.

        RFC 5464 lets a server return only the entries it has. That matters here
        because of what the client asks for: chatmail publishes its iroh relay and
        TURN server as shared metadata, core reads them before it offers "add a
        second device", and a relay that refuses the command outright leaves the
        client with an error where the truth is "this relay publishes neither".
        """
        match = re.search(r"\(([^)]*)\)", rest)
        wanted = []
        if match:
            wanted = [entry.strip('"') for entry in match.group(1).split() if entry.startswith("/")]
        if not wanted:
            wanted = sorted(self.server.store.metadata)
        pairs = []
        for entry in wanted:
            value = self.server.store.metadata.get(entry)
            if value is None:
                continue
            pairs.append('%s "%s"' % (entry, value.replace('"', '\\"')))
        self.send(("* METADATA \"\" (%s)" % " ".join(pairs)).encode())
        self.send(f"{tag} OK GETMETADATA completed".encode())

    def do_setmetadata(self, tag: str, rest: str) -> None:
        # The account metadata is the relay's to set, as it is on chatmail; a
        # client writing it is refused with a reason rather than with "unsupported",
        # which would say the command does not exist.
        self.send(f"{tag} NO [NOPERM] the account metadata is the relay's to set".encode())

    def finish(self) -> None:
        # A session that has ended must stop counting as idling, and must stop
        # being announced to: the store hands a delivery to every watcher of an
        # address, and a handler that is still in that list after its socket is
        # closed is written to, fails, and is logged as if the client had been
        # told. Registered in at LOGIN, so it goes out here.
        self.idling = False
        self.store.unwatch(self.account.address if self.account else "", self)
        super().finish()

    def notify_exists(self, mailbox) -> None:
        """Tell a connection that a mailbox grew.

        Sent whether or not the connection is idling: an unsolicited EXISTS is
        legal IMAP, and a client that is between commands needs it just as much as
        one sitting in IDLE, which is where the join stalled.
        """
        if os.environ.get("FAKE_RELAY_VERBOSE"):
            print("NOTIFY", self.account.address if self.account else "?", "selected", bool(self.selected is mailbox), "idling", self.idling, flush=True)
        self.announce(mailbox, "exists")

    def announce(self, mailbox, kind: str, message=None) -> None:
        """Send an unsolicited response about `mailbox`, if this connection has it open.

        RFC 3501 allows these at any point in the session, and a client between
        commands needs them as much as one sitting in IDLE: the numbering and
        the flags it holds are only as good as what the server reports.
        """
        if self.selected is not mailbox:
            return
        if kind == "exists":
            line = f"* {len(mailbox.messages)} EXISTS"
        else:
            try:
                index = mailbox.messages.index(message) + 1
            except ValueError:
                # The message left this mailbox before the news reached this
                # connection; there is nothing to report about it.
                return
            line = (
                f"* {index} FETCH (UID {message.uid} "
                f"FLAGS ({' '.join(sorted(message.flags))}))"
            )
        try:
            self.send(line.encode())
        except OSError:
            # The write failed, so this session is over whatever its thread has
            # noticed yet: drop it rather than count the announcement as made.
            self.store.unwatch(self.account.address if self.account else "", self)
            return
        if kind == "exists" and self.idling:
            self.told_exists = len(mailbox.messages)

    def do_idle(self, tag: str, rest: str) -> None:
        if not self.require_selected(tag):
            return
        # The tag is remembered: the DONE that ends the idle has to be answered
        # with the IDLE command's own tag, or the client sees a response to a
        # command it never sent and waits for one it will never get.
        self.idle_tag = tag
        self.idling = True
        self.send(b"+ idling")
        # A session that asks to idle is told the mailbox's state at the start
        # of the wait, but only when it has not been told that count already.
        # Repeating it unconditionally looks harmless and is not: a client reads
        # an unsolicited EXISTS as news, ends the wait to fetch, and starts
        # another one, so a relay that re-announces an unchanged count turns
        # IDLE into a busy loop. The narrowed multidevice run of 2026-12-29
        # counted 492 announcements of the same "* 1 EXISTS" and 981 IDLE
        # commands in 120 seconds that way.
        #
        # The one count worth repeating is one this session cannot be assumed to
        # have seen: an announcement that arrived while it was between commands
        # is handed to async-imap's unilateral handler and never reaches the
        # wait that follows, so it is repeated here exactly once.
        count = len(self.selected.messages)
        if count and count != self.told_exists:
            self.send(f"* {count} EXISTS".encode())
            self.told_exists = count


class SmtpHandler(socketserver.StreamRequestHandler):
    """One SMTP submission connection."""

    def handle(self) -> None:
        self.tls = not getattr(self.server, "starttls", False)
        self.tag = f"s{self.server.next_connection():03d}"
        if os.environ.get("FAKE_RELAY_VERBOSE"):
            print(f"SMTP[{self.tag}] connection", flush=True)
        self.send(b"220 fake relay ESMTP")
        sender = None
        recipients: list[str] = []
        self.account = None
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.strip().decode(errors="replace")
            upper = command.upper()
            if os.environ.get("FAKE_RELAY_VERBOSE"):
                print("SMTP <<", command[:80], flush=True)
            if upper.startswith(("EHLO", "HELO")):
                self.send(b"250-fake relay")
                self.send(b"250-SIZE 52428800")
                self.send(b"250-8BITMIME")
                if not self.tls:
                    self.send(b"250-STARTTLS")
                self.send(b"250 AUTH PLAIN LOGIN")
            elif upper == "STARTTLS":
                if self.tls:
                    self.send(b"503 5.5.1 already using TLS")
                    continue
                start_tls(self, b"220 2.0.0 ready to start TLS")
            elif upper.startswith("AUTH PLAIN"):
                parts = command.split(" ", 2)
                if len(parts) > 2:
                    self.authenticate_plain(parts[2])
                else:
                    self.send(b"334 ")
                    self.authenticate_plain(self.rfile.readline().strip().decode())
            elif upper.startswith("AUTH LOGIN"):
                self.send(b"334 VXNlcm5hbWU6")
                user = self.decode(self.rfile.readline())
                self.send(b"334 UGFzc3dvcmQ6")
                password = self.decode(self.rfile.readline())
                self.accept_credentials(user, password)
            elif upper.startswith("MAIL FROM"):
                match = re.search(r"<([^>]+)>", command)
                address = match.group(1) if match else ""
                # A chatmail relay only accepts mail from the account that
                # authenticated: sending as somebody else is what it refuses.
                # The tests rely on that, and so does anyone reading the relay
                # as a stand-in for a real one.
                if self.account and address and address.lower() != self.account.address.lower():
                    self.send(b"550 5.7.1 sender address rejected")
                    continue
                sender = command
                recipients = []
                self.send(b"250 2.1.0 ok")
            elif upper.startswith("RCPT TO"):
                match = re.search(r"<([^>]+)>", command)
                if match:
                    recipients.append(match.group(1))
                self.send(b"250 2.1.5 ok")
            elif upper == "DATA":
                self.send(b"354 end with <CRLF>.<CRLF>")
                lines = []
                while True:
                    data = self.rfile.readline()
                    if not data or data in (b".\r\n", b".\n"):
                        break
                    lines.append(data[1:] if data.startswith(b"..") else data)
                self.server.store.deliver(b"".join(lines), recipients)
                self.send(b"250 2.0.0 queued")
            elif upper == "QUIT":
                self.send(b"221 2.0.0 bye")
                return
            elif upper == "RSET":
                self.send(b"250 2.0.0 ok")
            else:
                self.send(b"250 2.0.0 ok")


    def decode(self, line: bytes) -> str:
        """Decode one base64 field of an AUTH exchange."""
        try:
            return base64.b64decode(line.strip() + b"===").decode(errors="replace")
        except Exception:
            return ""

    def authenticate_plain(self, argument: str) -> None:
        """Check AUTH PLAIN credentials against the accounts the relay holds."""
        decoded = self.decode(argument.encode())
        parts = decoded.split("\0")
        if len(parts) < 3:
            self.send(b"535 5.7.8 Authentication failed")
            return
        self.accept_credentials(parts[1], parts[2])

    def accept_credentials(self, user: str, password: str) -> None:
        """Accept a login the way the relay accepts an IMAP one.

        An account the relay has not seen is created on first login, as it is
        for IMAP: a test picks its own addresses, and the relay cannot know them
        in advance. An account it does know needs its own password, so a wrong
        password is still refused.
        """
        account = self.server.store.login(user, password)
        if account is None:
            self.send(b"535 5.7.8 Authentication failed")
            return
        self.account = account
        self.send(b"235 2.7.0 authentication successful")

    def send(self, line: bytes) -> None:
        self.wfile.write(line + CRLF)
        self.wfile.flush()


class NewAccountHandler(socketserver.BaseRequestHandler):
    """One HTTPS connection to the account endpoint.

    A chatmail relay hands out accounts at `POST /new`: the client sends an
    empty body and gets an address and password back. Core posts there when it
    configures from a `dcaccount:` QR code, and that is the path upstream's
    suite uses, so the relay answers it the same way.
    """

    def handle(self) -> None:
        # Read the request head. A client that closes before it is complete
        # leaves this loop on EOF rather than holding a handler open on a socket
        # that will never speak again.
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            data += chunk
            if len(data) > 65536:
                return
        request_line = data.split(b"\r\n", 1)[0].decode(errors="replace")
        if os.environ.get("FAKE_RELAY_VERBOSE"):
            print("HTTPS <<", request_line, flush=True)
        parts = request_line.split()
        method = parts[0] if parts else ""
        path = parts[1].split("?")[0] if len(parts) > 1 else ""
        if method == "GET" and path in (
            "/.well-known/autoconfig/mail/config-v1.1.xml",
            "/mail/config-v1.1.xml",
        ):
            body = self.autoconfig(self.server.relay.domain).encode()
            self.respond(b"200 OK", b"application/xml", body)
        elif method == "POST" and path == "/new":
            address, password = self.server.relay.new_account()
            body = json.dumps({"email": address, "password": password}).encode()
            self.respond(b"200 OK", b"application/json", body)
        elif method == "GET" and path == "/deliveries":
            address = self.address_in(parts[1])
            count = self.server.relay.store.deliveries.get(address, 0)
            body = json.dumps({"address": address, "delivered": count}).encode()
            self.respond(b"200 OK", b"application/json", body)
        elif method == "GET" and path == "/idling":
            address = self.address_in(parts[1])
            count = self.server.relay.store.idling(address)
            body = json.dumps({"address": address, "idling": count}).encode()
            self.respond(b"200 OK", b"application/json", body)
        elif method == "GET" and path in ("/", "/new"):
            self.respond(b"200 OK", b"text/plain", b"fake chatmail relay\n")
        else:
            self.respond(b"404 Not Found", b"text/plain", b"not found\n")

    def address_in(self, target: str) -> str:
        """The address a request target names, or an empty string."""
        for pair in target.partition("?")[2].split("&"):
            key, _, value = pair.partition("=")
            if key == "address":
                return urllib.parse.unquote(value)
        return ""

    def autoconfig(self, domain: str) -> str:
        """The settings a client should use for this domain.

        Core asks for these before it guesses hostnames, and without an answer
        it walks through `autoconfig.`, `mail.`, port 143 and finally
        `autoconfig.thunderbird.net`, which is somebody else's server. Answering
        here keeps a configure short and keeps the suite off the network.
        """
        server = f"""      <hostname>{domain}</hostname>
      <port>{{port}}</port>
      <socketType>SSL</socketType>
      <authentication>password-cleartext</authentication>
      <username>%EMAILADDRESS%</username>"""
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<clientConfig version="1.1">
  <emailProvider id="{domain}">
    <domain>{domain}</domain>
    <displayName>Fake relay</displayName>
    <displayShortName>relay</displayShortName>
    <incomingServer type="imap">
{server.format(port=993)}
    </incomingServer>
    <outgoingServer type="smtp">
{server.format(port=465)}
    </outgoingServer>
  </emailProvider>
</clientConfig>
"""

    def respond(self, status: bytes, content_type: bytes, body: bytes) -> None:
        head = (
            b"HTTP/1.1 " + status + CRLF
            + b"Content-Type: " + content_type + CRLF
            + b"Content-Length: " + str(len(body)).encode() + CRLF
            + b"Connection: close" + CRLF
            + CRLF
        )
        self.request.sendall(head + body)


class MultiplexHandler(socketserver.BaseRequestHandler):
    """Port 443: the account endpoint and the mail protocols share one port.

    chatmail answers IMAP and SMTP on 443 as well as on their own ports, which is
    what lets a client behind a network that allows only HTTPS configure at all.
    `test_configure_alternative_port` sets both ports to 443 and expects a
    configured account, so a relay that serves only the account endpoint there
    leaves core talking IMAP to an HTTP server until the test times out.

    ALPN tells the three apart, the way chatmail's own relay does it. Core asks
    for `imap` on a non-standard IMAP port and `smtp` on a non-standard SMTP
    port, and the handshake is over before any of the protocols starts, so no
    greeting has to be guessed at. A client that asks for neither is answered as
    HTTP, which is also nginx's default on that port.

    Guessing from the first line instead does not work: both mail clients wait
    for the server to greet them, and the greeting that satisfies one is a
    protocol error to the other. Core's SMTP client answers IMAP's `* OK` with
    `Unexpected greeting` (`src/smtp/connect.rs:214`) and never sends EHLO.
    """

    def handle(self) -> None:
        sock = self.request
        protocol = sock.selected_alpn_protocol()
        if protocol == "smtp":
            SmtpHandler(sock, self.client_address, self.server)
        elif protocol == "imap":
            ImapHandler(sock, self.client_address, self.server)
        else:
            NewAccountHandler(sock, self.client_address, self.server)


class Relay:
    """The fake relay: an IMAP server and an SMTP server over TLS, on loopback."""

    def __init__(self, domain: str = "localhost") -> None:
        self.domain = domain
        self.store = Store(domain)
        self.directory = tempfile.mkdtemp(prefix="fake-relay-")
        self.certificate = os.path.join(self.directory, "cert.pem")
        self.key = os.path.join(self.directory, "key.pem")
        self.context = None
        self.imap = None
        self.smtp = None
        self.https = None
        self.imap_starttls = None
        self.smtp_starttls = None
        self.mux = None

    def make_certificate(self) -> None:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", self.key, "-out", self.certificate,
                "-days", "2", "-subj", f"/CN={self.domain}",
                # A certificate made with `req -x509` and no extensions is a CA
                # certificate, and a TLS client refuses a CA as the server's own
                # certificate: rustls answers `CaUsedAsEndEntity` before it looks
                # at the hostname. So the extensions say what this certificate
                # is: a leaf, for these names, for server authentication.
                "-addext", "basicConstraints=critical,CA:FALSE",
                "-addext", "keyUsage=critical,digitalSignature,keyEncipherment",
                "-addext", "extendedKeyUsage=serverAuth",
                "-addext", "subjectAltName=" + ",".join(
                    f"DNS:{name}"
                    for name in (
                        self.domain,
                        f"imap.{self.domain}",
                        f"smtp.{self.domain}",
                        f"mail.{self.domain}",
                    )
                ) + ",IP:127.0.0.1",
            ],
            check=True,
            capture_output=True,
        )
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.certificate, self.key)
        # What the multiplexer on 443 routes by, and what chatmail's own relay
        # routes by: nginx there maps `$ssl_preread_alpn_protocols` to the https,
        # submissions or imaps port. Core asks for `imap` when the IMAP port is
        # not 993 (`src/imap/client.rs:41`) and for `smtp` when the SMTP port is
        # not 465 (`src/smtp/connect.rs:24`), so a client on 443 says which
        # protocol it speaks before a byte of either one is exchanged. A client
        # that asks for neither gets the account endpoint, which is nginx's
        # default there too.
        self.context.set_alpn_protocols(["imap", "smtp", "http/1.1"])

    def start(
        self,
        imap_port: int = 0,
        smtp_port: int = 0,
        https_port=None,
        imap_starttls_port=None,
        smtp_starttls_port=None,
        mux_port=None,
    ) -> None:
        """Start the servers.

        Ports default to zero, which lets the kernel pick them, so a test can
        run the relay without privileges. The account endpoint only starts when
        `https_port` is given, because the client only needs it for a
        `dcaccount:` QR code, and that QR code needs the standard ports anyway.

        The STARTTLS listeners only start when their port is given. A real
        chatmail relay answers on 143 and 587 as well as on 993 and 465, and
        core's own autoconfig asks for STARTTLS before it will send a password;
        a relay with only the TLS ports is a relay core cannot find.
        """
        if self.context is None:
            self.make_certificate()
        self.imap = self.serve(ImapHandler, imap_port)
        self.smtp = self.serve(SmtpHandler, smtp_port)
        if https_port is not None:
            self.https = self.serve(NewAccountHandler, https_port)
        if imap_starttls_port is not None:
            self.imap_starttls = self.serve(ImapHandler, imap_starttls_port, starttls=True)
        if smtp_starttls_port is not None:
            self.smtp_starttls = self.serve(SmtpHandler, smtp_starttls_port, starttls=True)
        if mux_port is not None:
            self.mux = self.serve(MultiplexHandler, mux_port)

    def serve(self, handler, port: int = 0, starttls: bool = False):
        """Serve one handler on one port.

        `starttls` leaves the socket plaintext until the handler upgrades it,
        which is what the 143 and 587 listeners do; without it the socket is
        wrapped before the handler sees it, which is what 993 and 465 do.
        """
        relay = self

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

            # A counter, not the thread id: the server reuses threads, so two
            # connections can share one, and a log that cannot tell them apart
            # cannot show which device did what.
            connections = 0

            def next_connection(self):
                self.connections += 1
                return self.connections

            def get_request(self):
                sock, address = self.socket.accept()
                if starttls:
                    return sock, address
                return relay.context.wrap_socket(sock, server_side=True), address

        server = Server(("127.0.0.1", port), handler)
        server.starttls = starttls
        server.store = self.store
        server.relay = relay
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server

    @property
    def imap_port(self) -> int:
        return self.imap.server_address[1]

    @property
    def smtp_port(self) -> int:
        return self.smtp.server_address[1]

    @property
    def https_port(self) -> int:
        return self.https.server_address[1]

    @property
    def mux_port(self) -> int:
        return self.mux.server_address[1]

    @property
    def imap_starttls_port(self) -> int:
        return self.imap_starttls.server_address[1]

    @property
    def smtp_starttls_port(self) -> int:
        return self.smtp_starttls.server_address[1]

    def new_account(self, name: str | None = None) -> tuple[str, str]:
        name = name or f"user{len(self.store.accounts) + 1}"
        address = f"{name}@{self.domain}"
        password = f"{name}-password"
        self.store.account(address, password)
        return address, password

    def inbox(self, address: str) -> Mailbox:
        return self.store.account(address).mailbox("INBOX")

    def accepted_for(self, address: str) -> list[bytes]:
        """The messages the relay accepted for this address, oldest first.

        This is the relay's own record rather than a mailbox: a message fetched and
        deleted by the client is still a message the relay carried, and that is what
        a test about the relay is asking."""
        with self.store.lock:
            return [raw for recipient, raw in self.store.accepted if recipient == address]

    def stop(self) -> None:
        for server in (self.imap, self.smtp, self.https, self.imap_starttls, self.smtp_starttls, self.mux):
            if server is not None:
                server.shutdown()
                server.server_close()
