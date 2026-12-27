"""Tests for the runner that serves the fake relay on chatmail's ports.

The runner's job is to refuse to run the suite against a relay that is not
there, so most of these tests are about the refusals: a domain core would
reject, a hosts entry that does not resolve to loopback, a port nobody is
listening on, and an account endpoint that answers with something other than
an account.
"""

import importlib.util
import json
import os
import pathlib
import socket
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_spec = importlib.util.spec_from_file_location("fake_relay_serve", HERE / "fake_relay_serve.py")
fake_relay_serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fake_relay_serve)

fake_relay = fake_relay_serve.fake_relay


def https_context():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def post(port, path="/new", method="POST"):
    request = urllib.request.Request(
        f"https://127.0.0.1:{port}{path}", data=b"" if method == "POST" else None, method=method
    )
    with urllib.request.urlopen(request, timeout=10, context=https_context()) as response:
        return response.status, response.read()


class AccountEndpointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.relay = fake_relay.Relay(domain="_relay.test")
        cls.relay.start(https_port=0)

    @classmethod
    def tearDownClass(cls):
        cls.relay.stop()

    def test_post_new_returns_an_account_on_the_relay_domain(self):
        status, body = post(self.relay.https_port)
        self.assertEqual(status, 200)
        account = json.loads(body)
        self.assertTrue(account["email"].endswith("@_relay.test"))
        self.assertTrue(account["password"])
        # The account the endpoint handed out is the one IMAP accepts.
        stored = self.relay.store.accounts[account["email"]]
        self.assertEqual(stored.password, account["password"])

    def test_two_posts_get_two_accounts(self):
        _, first = post(self.relay.https_port)
        _, second = post(self.relay.https_port)
        self.assertNotEqual(json.loads(first)["email"], json.loads(second)["email"])

    def test_the_autoconfig_document_names_the_relay_and_its_ports(self):
        status, body = post(
            self.relay.https_port,
            "/.well-known/autoconfig/mail/config-v1.1.xml",
            method="GET",
        )
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("<domain>_relay.test</domain>", text)
        self.assertIn("<hostname>_relay.test</hostname>", text)
        self.assertIn("<port>993</port>", text)
        self.assertIn("<port>465</port>", text)
        self.assertIn('type="imap"', text)
        self.assertIn('type="smtp"', text)

    def test_the_delivery_count_for_an_address_is_reported(self):
        address, _ = self.relay.new_account()
        status, body = post(
            self.relay.https_port, f"/deliveries?address={address}", method="GET"
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"address": address, "delivered": 0})
        self.relay.store.deliver(b"Subject: x\r\n\r\nx\r\n", [address])
        status, body = post(
            self.relay.https_port, f"/deliveries?address={address}", method="GET"
        )
        self.assertEqual(json.loads(body)["delivered"], 1)

    def test_a_query_without_an_address_names_nobody(self):
        status, body = post(self.relay.https_port, "/idling", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"address": "", "idling": 0})

    def test_get_answers_a_health_line(self):
        status, body = post(self.relay.https_port, "/", method="GET")
        self.assertEqual(status, 200)
        self.assertIn(b"fake chatmail relay", body)

    def test_another_path_is_not_found(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            post(self.relay.https_port, "/elsewhere")
        self.assertEqual(caught.exception.code, 404)

    def test_a_connection_that_says_nothing_is_dropped(self):
        context = https_context()
        with socket.create_connection(("127.0.0.1", self.relay.https_port), timeout=10) as raw:
            with context.wrap_socket(raw) as tls:
                tls.close()


class RunnerRefusalsTest(unittest.TestCase):
    def test_a_domain_core_would_reject_fails(self):
        with mock.patch.object(sys, "argv", ["fake_relay_serve.py", "--domain", "relay.test"]):
            with self.assertRaises(SystemExit):
                fake_relay_serve.main()

    def test_a_hosts_entry_that_cannot_be_written_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing", "hosts")
            with mock.patch.object(fake_relay_serve, "HOSTS_PATH", path):
                with self.assertRaises(SystemExit) as caught:
                    fake_relay_serve.add_hosts_entry("_relay.test")
        self.assertEqual(caught.exception.code, 1)

    def test_a_hosts_entry_that_is_already_there_is_left_alone(self):
        with tempfile.NamedTemporaryFile("w", suffix="hosts", delete=False) as f:
            f.write(
                "127.0.0.1 _relay.test imap._relay.test smtp._relay.test autoconfig._relay.test\n"
            )
            path = f.name
        try:
            with mock.patch.object(fake_relay_serve, "HOSTS_PATH", path):
                fake_relay_serve.add_hosts_entry("_relay.test")
            self.assertEqual(pathlib.Path(path).read_text().count("_relay.test"), 4)
        finally:
            os.unlink(path)

    def test_a_hosts_entry_is_appended_with_all_three_names(self):
        with tempfile.NamedTemporaryFile("w", suffix="hosts", delete=False) as f:
            f.write("127.0.0.1 localhost\n")
            path = f.name
        try:
            with mock.patch.object(fake_relay_serve, "HOSTS_PATH", path):
                fake_relay_serve.add_hosts_entry("_relay.test")
            text = pathlib.Path(path).read_text()
        finally:
            os.unlink(path)
        self.assertIn(
            "127.0.0.1 _relay.test imap._relay.test smtp._relay.test autoconfig._relay.test", text
        )

    def test_a_domain_that_resolves_elsewhere_fails(self):
        with mock.patch.object(
            fake_relay_serve.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.2", 443))]
        ):
            with self.assertRaises(SystemExit) as caught:
                fake_relay_serve.check_hosts("_relay.test")
        self.assertEqual(caught.exception.code, 1)

    def test_a_domain_that_does_not_resolve_fails(self):
        with mock.patch.object(
            fake_relay_serve.socket, "getaddrinfo", side_effect=socket.gaierror("nope")
        ):
            with self.assertRaises(SystemExit):
                fake_relay_serve.check_hosts("_relay.test")

    def test_a_port_nobody_listens_on_fails(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(SystemExit):
            fake_relay_serve.check_port(port)

    def test_an_endpoint_without_an_account_fails(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        relay = fake_relay.Relay(domain="_relay.test")
        relay.make_certificate()
        context.load_cert_chain(relay.certificate, relay.key)

        def answer():
            conn, _ = server.accept()
            with context.wrap_socket(conn, server_side=True) as tls:
                tls.recv(4096)
                tls.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\nConnection: close\r\n\r\nnoaccount"
                )
            server.close()

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        with self.assertRaises(SystemExit):
            fake_relay_serve.check_https("_relay.test", port)
        thread.join(timeout=10)

    def test_an_endpoint_that_does_not_answer_fails(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with self.assertRaises(SystemExit):
            fake_relay_serve.check_https("_relay.test", port)


class RunnerChecksPassTest(unittest.TestCase):
    def test_a_running_relay_passes_every_check(self):
        relay = fake_relay.Relay(domain="_relay.test")
        relay.start(imap_port=0, smtp_port=0, https_port=0)
        try:
            with mock.patch.object(
                fake_relay_serve.socket,
                "getaddrinfo",
                return_value=[(2, 1, 6, "", ("127.0.0.1", 443))],
            ):
                fake_relay_serve.check_hosts("_relay.test")
            fake_relay_serve.check_port(relay.imap_port)
            fake_relay_serve.check_port(relay.smtp_port)
            fake_relay_serve.check_https("_relay.test", relay.https_port)
        finally:
            relay.stop()


class MainFlowTest(unittest.TestCase):
    """The runner's own flow, with the machine it runs on stood in for."""

    def run_main(self, argv, *, start_error=None, sleeps=1):
        started = {}
        relay = mock.Mock()

        def fake_start(**kwargs):
            if start_error is not None:
                raise start_error
            started.update(kwargs)

        relay.start.side_effect = fake_start
        sleeps_left = [sleeps]

        def sleep(_seconds):
            sleeps_left[0] -= 1
            if sleeps_left[0] <= 0:
                raise KeyboardInterrupt

        with mock.patch.object(sys, "argv", ["fake_relay_serve.py"] + argv), \
                mock.patch.object(fake_relay_serve, "add_hosts_entry") as added, \
                mock.patch.object(fake_relay_serve, "check_hosts") as hosts, \
                mock.patch.object(fake_relay_serve, "check_port") as port, \
                mock.patch.object(fake_relay_serve, "check_https") as https, \
                mock.patch.object(fake_relay_serve.fake_relay, "Relay", return_value=relay), \
                mock.patch.object(fake_relay_serve.time, "sleep", side_effect=sleep):
            fake_relay_serve.main()
        return started, added, hosts, port, https, relay

    def test_it_serves_the_standard_ports_and_stops_on_interrupt(self):
        started, added, hosts, port, https, relay = self.run_main(["--domain", "_relay.test"])
        added.assert_called_once_with("_relay.test")
        hosts.assert_called_once_with("_relay.test")
        self.assertEqual(
            started,
            {
                "imap_port": 993,
                "smtp_port": 465,
                # 443 is the multiplexer: it answers the account endpoint and
                # both mail protocols, so there is no bare HTTPS server beside it.
                "https_port": None,
                "mux_port": 443,
                "imap_starttls_port": 143,
                "smtp_starttls_port": 587,
            },
        )
        # Both pairs, because core's autoconfig offers STARTTLS on 143 and 587
        # before it will send a password: a relay on only 993 and 465 is one it
        # cannot find.
        self.assertEqual([call.args[0] for call in port.call_args_list], [993, 465, 143, 587])
        https.assert_called_once_with("_relay.test", 443)
        relay.stop.assert_called_once_with()

    def test_verbose_turns_the_protocol_log_on_inside_the_process(self):
        # sudo resets the environment, so the variable the relay reads has to be
        # set by the runner itself or the sessions are never logged.
        saved = os.environ.pop("FAKE_RELAY_VERBOSE", None)
        self.addCleanup(lambda: os.environ.pop("FAKE_RELAY_VERBOSE", None))
        self.run_main(["--domain", "_relay.test", "--verbose", "--check-only"])
        self.assertEqual(os.environ.get("FAKE_RELAY_VERBOSE"), "1")

    def test_check_only_serves_nothing_and_returns(self):
        started, added, _hosts, _port, https, relay = self.run_main(
            ["--domain", "_relay.test", "--check-only"]
        )
        self.assertEqual(started, {})
        relay.start.assert_not_called()
        https.assert_called_once_with("_relay.test", 443)

    def test_a_port_that_cannot_be_bound_fails_with_the_reason(self):
        with self.assertRaises(SystemExit) as caught:
            self.run_main(
                ["--domain", "_relay.test"], start_error=PermissionError(13, "Permission denied")
            )
        self.assertEqual(caught.exception.code, 1)

    def test_a_hosts_file_that_cannot_be_appended_to_fails(self):
        with tempfile.NamedTemporaryFile("w", suffix="hosts", delete=False) as f:
            f.write("127.0.0.1 localhost\n")
            path = f.name
        os.chmod(path, 0o444)
        try:
            with mock.patch.object(fake_relay_serve, "HOSTS_PATH", path):
                with self.assertRaises(SystemExit) as caught:
                    fake_relay_serve.add_hosts_entry("_relay.test")
        finally:
            os.chmod(path, 0o644)
            os.unlink(path)
        self.assertEqual(caught.exception.code, 1)

    def test_a_hosts_file_that_cannot_be_read_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(fake_relay_serve, "HOSTS_PATH", directory):
                with self.assertRaises(SystemExit) as caught:
                    fake_relay_serve.add_hosts_entry("_relay.test")
        self.assertEqual(caught.exception.code, 1)

    def test_the_entry_point_runs_main(self):
        path = HERE / "fake_relay_serve.py"
        spec = importlib.util.spec_from_file_location("__main__", path)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "argv", ["fake_relay_serve.py", "--domain", "relay.test"]):
            with self.assertRaises(SystemExit):
                spec.loader.exec_module(module)

    def test_the_domain_can_come_from_the_environment(self):
        started, added, _hosts, _port, _https, _relay = self.run_main(
            ["--check-only"], sleeps=1
        )
        with mock.patch.dict(os.environ, {"CHATMAIL_DOMAIN": "_env.test"}), \
                mock.patch.object(sys, "argv", ["fake_relay_serve.py", "--check-only"]), \
                mock.patch.object(fake_relay_serve, "add_hosts_entry") as added, \
                mock.patch.object(fake_relay_serve, "check_hosts"), \
                mock.patch.object(fake_relay_serve, "check_port"), \
                mock.patch.object(fake_relay_serve, "check_https"):
            fake_relay_serve.main()
        added.assert_called_once_with("_env.test")


if __name__ == "__main__":
    unittest.main()
