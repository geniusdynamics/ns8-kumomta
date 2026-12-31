import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import MagicMock, patch

from kumod_bench import Bench, docker_available, kumo, message
from test_inbound_policy import KEY, SRS, ZONES, rule
import kumomta_scanner as scanner

PRIMARY = "e7402894-8fbb-4f45-ad7e-4cda4dc06da4"
STANDBY = "186ae35c-be94-4f28-af43-e03c9e8faa1b"
CONSUMER = "0ae1d312-2a14-4cf4-83f7-53d85f98a8bb"
TOKEN = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
PASS = b'{"action":"no action","score":0,"is_skipped":false}'
REJECT = b'{"action":"reject","score":0,"is_skipped":false}'


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        server = self.server
        server.requests.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
        status = 401 if self.headers.get("Password") != TOKEN else server.status
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for key, value in server.extra:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(server.body)


class ManagedScannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "cert.pem"
            key = Path(directory) / "key.pem"
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-days", "2", "-subj", "/CN=rspamd.test",
                "-addext", "subjectAltName=DNS:rspamd.test", "-out", str(cert), "-keyout", str(key),
            ], check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            cls.ca = cert.read_text()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.requests = []
        self.server.status = 200
        self.server.extra = []
        self.server.body = PASS
        self.endpoint = {
            "state": "available", "host": "127.0.0.1", "port": self.server.server_port,
            "tls_name": "rspamd.test", "av_mode": "required", "max_bytes": scanner.MAX_BYTES,
        }
        self.credentials = {"tls_name": "rspamd.test", "token": TOKEN, "ca": self.ca}

    def call(self, required=False, credentials=None, endpoint=None):
        return scanner.scan_endpoint(
            endpoint or self.endpoint, credentials or self.credentials, b"raw\r\n",
            [("Rcpt", "foo@example.org"), ("Rcpt", "bar@example.org")],
            required, time.monotonic() + 2,
        )

    def test_pinned_tls_verdict_and_raw_envelope(self):
        self.assertEqual(self.call(), "pass")
        path, headers, raw = self.server.requests[0]
        self.assertEqual(path, "/checkv2")
        self.assertEqual(raw, b"raw\r\n")
        self.assertEqual(headers.get_all("Rcpt"), ["foo@example.org", "bar@example.org"])
        self.assertEqual(headers["Host"], f"rspamd.test:{self.server.server_port}")

    def test_wrong_hostname_or_trust_never_sends_credential(self):
        self.assertEqual(self.call(endpoint=dict(self.endpoint, tls_name="other.test")), "tls")
        self.assertEqual(self.call(credentials=dict(self.credentials, ca="")), "tls")
        self.assertEqual(self.server.requests, [])

    def test_auth_redirect_size_and_temporary_status(self):
        self.assertEqual(self.call(credentials=dict(self.credentials, token="Wrong")), "auth")
        for code, result in [(302, "protocol"), (413, "size"), (422, "incomplete"),
                             (429, "retry"), (503, "retry")]:
            with self.subTest(code=code):
                self.server.status = code
                self.server.extra = [("Location", "/unexpected")]
                self.assertEqual(self.call(), result)
        self.assertEqual(self.call(required=True), "incomplete")
        self.assertTrue(all(item[0] == "/checkv2" for item in self.server.requests))

    def test_required_av_proof_is_exact_and_applies_to_reject(self):
        self.assertEqual(self.call(required=True), "av_mode")
        for extra in [
            [("X-NS8-AV-Mode", "off")],
            [("X-NS8-AV-Mode", "required, off")],
            [("X-NS8-AV-Mode", "required"), ("x-ns8-av-mode", "required")],
        ]:
            self.server.extra = extra
            self.assertEqual(self.call(required=True), "av_mode")
        self.server.extra = [("x-ns8-av-mode", "required")]
        self.assertEqual(self.call(required=True), "pass")
        self.server.body = REJECT
        self.assertEqual(self.call(required=True), "reject")

    def test_malformed_and_incomplete_verdicts(self):
        for malformed in [
            b'{}', b'[]', b'invalid', b'\xff', PASS + b'[]',
            PASS.replace(b'false', b'0'), PASS.replace(b'false', b'true'),
            PASS.replace(b'"score":0', b'"score":true'),
            PASS.replace(b'"score":0', b'"score":NaN'),
            PASS.replace(b'"score":0', b'"score":1e2000'),
            PASS.replace(b'"score":0', b'"score":0,"score":1'),
            PASS.replace(b'no action', b'custom'),
            PASS.replace(b'"no action"', b'[]'),
            PASS + b' ' * scanner.MAX_REPLY,
        ]:
            self.server.body = malformed
            with self.subTest(body=malformed[:100]):
                self.assertEqual(self.call(), "protocol")
        self.server.body = PASS
        self.server.extra = [("Content-Length", str(len(PASS) + 20))]
        self.assertEqual(self.call(), "protocol")

    def test_only_unavailability_uses_standby(self):
        settings = dict(kumo.DEFAULTS, scanner_mode="antivirus", scanner_providers=[PRIMARY, STANDBY])
        with patch.object(scanner, "snapshot", return_value={PRIMARY: self.endpoint, STANDBY: self.endpoint}), \
                patch.object(scanner, "binding", return_value=self.credentials), \
                patch.object(scanner, "scan_endpoint") as call:
            for failure in ("protocol", "auth", "reject", "av_mode", "tls", "incomplete"):
                call.reset_mock(side_effect=True)
                call.return_value = failure
                self.assertEqual(scanner.scan(settings, b"body", []), failure)
                call.assert_called_once()
            call.reset_mock()
            call.side_effect = ["retry", "pass"]
            self.assertEqual(scanner.scan(settings, b"body", []), "pass")
            self.assertEqual(call.call_count, 2)

        with patch.object(scanner, "snapshot", return_value={PRIMARY: dict(self.endpoint, av_mode="off")}), \
                patch.object(scanner, "binding", return_value=self.credentials), \
                patch.object(scanner, "scan_endpoint") as call:
            self.assertEqual(scanner.scan(settings, b"body", []), "av_mode")
            self.assertEqual(scanner.scan(dict(settings, scanner_max_bytes=3), b"body", []), "size")
            call.assert_not_called()

    def test_gateway_503_uses_standby_only_in_spam_mode(self):
        settings = dict(kumo.DEFAULTS, scanner_providers=[PRIMARY, STANDBY])
        self.server.status = 503
        scan_endpoint = scanner.scan_endpoint

        for mode, av, expected, attempts in [
            ("antivirus", "required", "incomplete", 1),
            ("spam", "off", "pass", 2),
        ]:
            with self.subTest(mode=mode):
                primary = dict(self.endpoint, av_mode=av)
                standby = dict(primary, module="rspamd2")

                def call(endpoint, *args):
                    return "pass" if endpoint is standby else scan_endpoint(endpoint, *args)

                with patch.object(scanner, "snapshot", return_value={PRIMARY: primary, STANDBY: standby}), \
                        patch.object(scanner, "binding", return_value=self.credentials), \
                        patch.object(scanner, "scan_endpoint", side_effect=call) as mocked:
                    self.assertEqual(scanner.scan(dict(settings, scanner_mode=mode), b"body", []), expected)
                    self.assertEqual(mocked.call_count, attempts)

    def test_discovery_rejects_changed_identity_and_expired_data(self):
        raw = {"host": "10.5.4.2", "node": "2", "module_uuid": PRIMARY,
               "version": "1", "scheme": "https", "port": "20000", "path": "/checkv2",
               "auth": "password-header", "max_bytes": "10485760",
               "tls_name": "rspamd.test", "av_mode": "required"}
        rdb = MagicMock()
        rdb.hget.return_value = "10.5.4.2"
        rdb.hgetall.return_value = raw
        self.assertEqual(scanner.provider_record(rdb, "rspamd1", "2", PRIMARY)["state"], "available")
        for key, value in [("host", "10.5.4.3"), ("node", "3"), ("module_uuid", STANDBY),
                           ("scheme", "http"), ("path", "/other"), ("tls_name", "10.5.4.2")]:
            rdb.hgetall.return_value = dict(raw, **{key: value})
            self.assertEqual(scanner.provider_record(rdb, "rspamd1", "2", PRIMARY)["state"], "identity")
        with patch.object(scanner, "read_json", return_value={"expires": 1, "endpoints": {PRIMARY: raw}}):
            self.assertEqual(scanner.snapshot(), {})

    def test_binding_is_private_and_owner_bound(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(scanner, "BINDINGS", Path(directory) / "bindings"), \
                patch.dict(os.environ, MODULE_UUID=CONSUMER), \
                patch.dict(sys.modules, {"kumomta_ns8": kumo}):
            scanner.provision(dict(self.credentials, uuid=PRIMARY))
            path = scanner.BINDINGS / f"{PRIMARY}.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(scanner.binding(PRIMARY)["token"], TOKEN)
            self.assertEqual(scanner.binding(STANDBY), {})
            with patch.dict(os.environ, MODULE_UUID=STANDBY):
                self.assertEqual(scanner.binding(PRIMARY), {})

    @unittest.skipUnless(docker_available(), "Container engine is not available")
    def test_smtp_transaction_scanned_once_before_fanout(self):
        bench = Bench(api=True, secrets={"srs_key": KEY}, dns_zones=ZONES)
        bench.settings.update(
            scanner_mode="antivirus",
            scanner_providers=[PRIMARY],
            srs_domain=SRS,
            reply_domain="reply.bench.test",
            inbound_routes=[{"domain": "relay.bench.test", "host": bench.sink_host, "port": bench.sink_port}],
            forward_destinations=[{"id": "d1", "address": "target@dest.bench.test", "status": "verified", "owner": ""}],
            inbound_rules=[
                rule("exact", "alias.bench.test", "exact", "forward", destinations=["d1"]),
                rule("catch", "catch.bench.test", "", "forward", match="catch_all", destinations=["d1"]),
                rule("mask", "mask.bench.test", "mask", "forward", destinations=["d1"], reply_through=True),
            ],
        )
        sender = "sender@sender.test"
        primary = "exact@alias.bench.test"
        mixed = [primary, "anything@catch.bench.test", "mask@mask.bench.test", "other@relay.bench.test"]
        raw = message(sender, primary, "Original before forwarding").encode()
        with patch.dict(os.environ, MODULE_UUID=CONSUMER), bench, \
                patch.dict(sys.modules, {"kumomta_ns8": kumo}):
            scanner.provision(dict(self.credentials, uuid=PRIMARY))
            scanner.DISCOVERY.write_text(json.dumps({
                "expires": time.time() + 60, "endpoints": {PRIMARY: self.endpoint},
            }))

            # Required AV rejects stale discovery that still says required.
            self.assertEqual(bench.send(sender, [primary], raw)["DATA"][0], 451)
            self.server.extra = [("X-NS8-AV-Mode", "required")]
            self.server.body = REJECT
            self.assertEqual(bench.send(sender, mixed, raw)["DATA"][0], 550)
            self.assertEqual(self.server.requests[-1][1].get_all("Rcpt"), mixed)
            self.assertEqual(self.server.requests[-1][2], raw)
            self.assertEqual(len(self.server.requests), 2)
            self.assertEqual(bench.sink.messages, [])

            self.server.body = PASS
            result = bench.send(sender, mixed, raw)
            self.assertEqual(result["DATA"][0], 250, result)
            self.assertEqual(len(self.server.requests), 3)
            deliveries = bench.sink.wait(2)
            self.assertTrue(any("target@dest.bench.test" in x["recipients"] for x in deliveries))
            self.assertTrue(any("other@relay.bench.test" in x["recipients"] for x in deliveries))

            scanner.DISCOVERY.unlink()
            self.assertEqual(bench.send(sender, [primary], raw)["DATA"][0], 451)
            self.assertEqual(bench.send(sender, ["other@relay.bench.test"], raw)["DATA"][0], 250)
            self.assertEqual(len(self.server.requests), 3)
