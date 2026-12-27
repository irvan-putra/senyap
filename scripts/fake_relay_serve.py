"""Serve the fake relay on the ports a real chatmail relay uses.

Upstream's suite configures accounts from a `dcaccount:` QR code, which means
core posts to `https://<domain>/new` and then talks IMAP and SMTP to the
standard ports of that domain: 993 and 465 TLS first, and 143 and 587 in
plaintext until the client sends STARTTLS. Both kinds are needed, not only the
TLS pair: core's own autoconfig offers STARTTLS before it will send a password,
and with nothing listening on 143 and 587 it gives up with "Could not find your
mail server" - which is how `test_configure_starttls` failed while testing
nothing at all. The in-process relay in `fake_relay.py` picks its own ports,
which is right for the fork's own tests but useless here: core derives the
ports from the address, not from the test.

So this runner does the parts a test process cannot do for itself:

  * binds 443, 993, 465, 143 and 587 (all privileged, so it wants root or the
    capability),
  * points the relay's domain at loopback through /etc/hosts, so core's own
    resolver finds it,
  * and then refuses to pretend: if any of that did not take, it exits with a
    message naming what failed instead of letting the suite run against
    nothing.

Core accepts a self-signed certificate for a hostname starting with `_`
(`src/net/tls/danger.rs`), which is why the domain has to start with one.

    sudo python3 scripts/fake_relay_serve.py --domain _relay.test
"""

import argparse
import os
import socket
import ssl
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fake_relay  # noqa: E402

HOSTS_PATH = "/etc/hosts"
DEFAULT_DOMAIN = "_relay.test"


def fail(reason: str) -> None:
    print(f"fake relay: {reason}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def add_hosts_entry(domain: str) -> None:
    """Point the domain, and imap./smtp. below it, at loopback."""
    names = [domain, f"imap.{domain}", f"smtp.{domain}", f"autoconfig.{domain}"]
    try:
        with open(HOSTS_PATH, encoding="utf-8") as f:
            existing = f.read()
    except OSError as e:
        fail(f"cannot read {HOSTS_PATH}: {e}")
    if all(name in existing.split() for name in names):
        return
    line = "127.0.0.1 " + " ".join(names) + "\n"
    try:
        with open(HOSTS_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError as e:
        fail(
            f"cannot add {names} to {HOSTS_PATH}: {e}. "
            "Run this with the privilege to edit it; without the entry core "
            "cannot resolve the relay domain and the suite would test nothing."
        )


def check_hosts(domain: str) -> None:
    try:
        resolved = socket.getaddrinfo(domain, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        fail(f"the hosts entry for {domain} did not take: {e}")
    addresses = {entry[4][0] for entry in resolved}
    if addresses != {"127.0.0.1"}:
        fail(f"{domain} resolves to {sorted(addresses)}, not 127.0.0.1")


def check_port(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        if sock.connect_ex(("127.0.0.1", port)) != 0:
            fail(f"nothing is listening on 127.0.0.1:{port}")


def check_https(domain: str, port: int) -> None:
    """Post to the account endpoint the way core does, and read the answer."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(f"https://127.0.0.1:{port}/new", data=b"", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            body = response.read()
    except Exception as e:  # noqa: BLE001 - any failure here is the same failure
        fail(f"the account endpoint on port {port} did not answer: {e}")
    if b"password" not in body:
        fail(f"the account endpoint answered {body!r}, which carries no account")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", default=os.environ.get("CHATMAIL_DOMAIN", DEFAULT_DOMAIN))
    parser.add_argument(
        "--https-port",
        type=int,
        default=443,
        help="the port the account endpoint answers on. IMAP and SMTP answer "
        "there too, because chatmail serves all three on 443 and a client behind "
        "an HTTPS-only network configures through it",
    )
    parser.add_argument("--imap-port", type=int, default=993)
    parser.add_argument("--smtp-port", type=int, default=465)
    parser.add_argument("--imap-starttls-port", type=int, default=143)
    parser.add_argument("--smtp-starttls-port", type=int, default=587)
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="log every protocol line of every session. The environment variable "
        "FAKE_RELAY_VERBOSE does the same, but this survives sudo's environment "
        "reset, and a run that cannot see its sessions cannot say why a test "
        "downloaded a message twice",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="check the hosts entry and the ports of a relay that is already running",
    )
    args = parser.parse_args()

    if args.verbose:
        os.environ["FAKE_RELAY_VERBOSE"] = "1"

    if not args.domain.startswith("_"):
        fail(
            f"domain {args.domain!r} does not start with '_', so core will not "
            "accept the relay's self-signed certificate"
        )

    add_hosts_entry(args.domain)
    check_hosts(args.domain)

    if not args.check_only:
        relay = fake_relay.Relay(domain=args.domain)
        relay.make_certificate()
        try:
            relay.start(
                imap_port=args.imap_port,
                smtp_port=args.smtp_port,
                # 443 is the multiplexer, not a bare HTTPS server: it answers the
                # account endpoint, and IMAP and SMTP as well.
                https_port=None,
                mux_port=args.https_port,
                imap_starttls_port=args.imap_starttls_port,
                smtp_starttls_port=args.smtp_starttls_port,
            )
        except OSError as e:
            fail(
                f"cannot bind ports {args.imap_port}/{args.smtp_port}/{args.https_port} "
                f"or the STARTTLS pair {args.imap_starttls_port}/{args.smtp_starttls_port}: {e}. "
                "A privileged port needs root or CAP_NET_BIND_SERVICE; the suite "
                "cannot configure an account without them."
            )
        print(f"fake relay ready on {args.domain}", flush=True)

    check_port(args.imap_port)
    check_port(args.smtp_port)
    check_port(args.imap_starttls_port)
    check_port(args.smtp_starttls_port)
    check_https(args.domain, args.https_port)

    if args.check_only:
        print("fake relay checks passed", flush=True)
        return

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        relay.stop()


if __name__ == "__main__":
    main()
