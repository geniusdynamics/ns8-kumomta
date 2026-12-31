# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

"""Policy test bench: the rendered KumoMTA policy in the pinned image.

Renders the policy with kumomta_ns8.render() from test settings, runs kumod
of the image pinned in build-images.sh in Docker (host network), and
captures what it delivers with a small SMTP sink that stands in for the
smarthost, so every outbound delivery, forwarded or not, reaches the sink.

Used by tests/test_inbound_policy.py. Needs Docker and the image (pulled on
first use); the tests are skipped without Docker.
"""

import json
import os
from pathlib import Path
import re
import shutil
import smtplib
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import base64
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "imageroot/pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock()}):
    import kumomta_ns8 as kumo
    import kumomta_inbound as inbound

TEMPLATE = ROOT / "imageroot/templates/init.lua"
ENGINE = os.environ.get("KUMOD_BENCH_ENGINE", "docker")


def pinned_image():
    text = (ROOT / "build-images.sh").read_text()
    version = re.search(r"^KUMOMTA_VERSION=(\S+)", text, re.M).group(1)
    return f"ghcr.io/kumocorp/kumomta:{version}"


def docker_available():
    """True when Docker answers. With KUMOD_BENCH_REQUIRED=1 (the CI) a
    missing Docker is an error, not a silent skip"""
    if os.environ.get("KUMOD_BENCH_REQUIRED") == "1":
        return True
    if not shutil.which(ENGINE):
        return False
    return subprocess.run([ENGINE, "info"], capture_output=True).returncode == 0


def host_address():
    """A non-loopback address of this machine: KumoMTA refuses to deliver
    to loopback addresses (prohibited_hosts), so the sink listens here"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            address = s.getsockname()[0]
        except OSError:
            address = ""
    if address and not address.startswith("127."):
        return address
    out = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    for candidate in out:
        if "." in candidate and not candidate.startswith("127."):
            return candidate
    raise RuntimeError("no non-loopback IPv4 address for the SMTP sink")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------------
# SMTP sink
# --------------------------------------------------------------------------

class _SinkHandler(socketserver.StreamRequestHandler):
    def reply(self, line):
        self.wfile.write((line + "\r\n").encode())
        self.wfile.flush()

    def handle(self):
        self.reply("220 sink ESMTP")
        sender, rcpts = None, []
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode(errors="replace").rstrip("\r\n")
            cmd = line[:4].upper()
            if cmd in ("EHLO", "HELO"):
                self.reply("250-sink")
                self.reply("250 8BITMIME")
            elif cmd == "MAIL":
                sender = re.search(r"<(.*?)>", line).group(1)
                rcpts = []
                self.reply("250 ok")
            elif cmd == "RCPT":
                rcpts.append(re.search(r"<(.*?)>", line).group(1))
                self.reply("250 ok")
            elif cmd == "DATA":
                self.reply("354 go")
                data = []
                while True:
                    chunk = self.rfile.readline()
                    if not chunk or chunk in (b".\r\n", b".\n"):
                        break
                    if chunk.startswith(b".."):
                        chunk = chunk[1:]
                    data.append(chunk)
                self.server.messages.append({"sender": sender, "recipients": rcpts,
                                             "data": b"".join(data).decode(errors="replace")})
                self.reply("250 queued")
            elif cmd == "RSET":
                sender, rcpts = None, []
                self.reply("250 ok")
            elif cmd == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class SmtpSink(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port):
        super().__init__(("0.0.0.0", port), _SinkHandler)
        self.messages = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def wait(self, count, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if len(self.messages) >= count:
                return self.messages
            time.sleep(0.2)
        return self.messages


# --------------------------------------------------------------------------
# kumod in Docker
# --------------------------------------------------------------------------

class Bench:
    """kumod with the policy rendered from settings. Use as a context
    manager; self.sink holds the delivered messages."""

    def __init__(self, settings=None, secrets=None, dns_zones=None, api=False):
        self.port = free_port()
        self.http_port = free_port()
        # api: run kumomta-api (internal endpoints, inbound store) in this
        # process, with the bench directory as its state directory
        self.api = api
        self.api_port = free_port() if api else 0
        self.api_server = None
        self.api_module = None
        self.cwd = None
        self.sink_port = free_port()
        self.sink_host = host_address()
        self.base = Path(tempfile.mkdtemp(prefix="kumod-bench-"))
        overrides = {
            "hostname": "mx.bench.test",
            "inbound_enabled": True,
            "inbound_port": self.port,
            "submission_enabled": False,
            # The test client connects from 127.0.0.1: untrusted unless a
            # test turns the loopback trust on
            "trust_loopback": False,
            "cluster_relay": False,
            # Every outbound delivery goes to the sink
            "smarthost_enabled": True,
            "smarthost_host": self.sink_host,
            "smarthost_port": self.sink_port,
            "smarthost_tls": "disabled",
            "retry_interval": "10s",
        }
        overrides.update(settings or {})
        self.settings = kumo.load_settings()
        self.settings.update(overrides)
        self.extra_secrets = secrets or {}
        # Zone files served by a KumoMTA Test resolver instead of the real
        # DNS, so SPF, DKIM and DMARC lookups give known answers
        self.dns_zones = list(dns_zones or [])
        self.container = None
        self.sink = None

    # -- files ------------------------------------------------------------

    def _write(self, rel, content, mode=0o644):
        path = self.base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content) if isinstance(content, str) else path.write_bytes(content)
        os.chmod(path, mode)

    def env(self):
        env = {"TCP_PORT": str(self.http_port)}
        if self.api:
            env["TCP_PORTS"] = f"{self.http_port},{self.api_port}"
        return env

    def render(self):
        cwd = os.getcwd()
        os.chdir(self.base)
        try:
            if self.api and (self.base / kumo.SETTINGS_FILE).exists():
                # kumomta-api changes settings.json: render what it holds
                self.settings = kumo.load_settings()
            with patch.dict(os.environ, self.env()), \
                    patch.object(kumo, "cluster_info", return_value=("", "")):
                files = kumo.render(self.settings, str(TEMPLATE))
        finally:
            os.chdir(cwd)
        if self.dns_zones:
            zones = ",\n".join(f"[[\n{zone}\n]]" for zone in self.dns_zones)
            files["init.lua"] = files["init.lua"].replace(
                "kumo.on('init', function()",
                "kumo.on('init', function()\n  -- kumod_bench.py: fixed DNS data\n"
                f"  kumo.dns.configure_resolver {{ Test = {{ zones = {{ {zones} }} }} }}", 1)
        for name, content in files.items():
            self._write(f"kumomta/{name}", content)
        return files

    def prepare(self):
        self.api_password = kumo.genpw()
        self._write("secrets/api_password", self.api_password)
        self._write("secrets/metrics_password", kumo.genpw())
        self._write("secrets/smtp_users.toml", "")
        self._write("secrets/integrations.toml", "")
        for name, value in self.extra_secrets.items():
            self._write(f"secrets/{name}", value)
        tls = self.base / "tls"
        tls.mkdir(exist_ok=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-subj", "/CN=mx.bench.test", "-keyout", str(tls / "key.pem"),
                        "-out", str(tls / "cert.pem")], check=True, capture_output=True)
        for p in tls.iterdir():
            os.chmod(p, 0o644)
        for d in ("spool", "logs", "dkim"):
            (self.base / d).mkdir(exist_ok=True)
            os.chmod(self.base / d, 0o777)
        os.chmod(self.base, 0o755)
        (self.base / "kumomta").mkdir(exist_ok=True)
        for d in ("kumomta", "secrets", "tls"):
            os.chmod(self.base / d, 0o755)
        self.internal_token = kumo.genpw(48)
        self._write("secrets/internal_token", self.internal_token)
        if self.api:
            self._write("secrets/api.env", f"KUMO_API_USER={kumo.API_USER}\nKUMO_API_PASSWORD={self.api_password}\n",
                        0o600)
            cwd = os.getcwd()
            os.chdir(self.base)
            try:
                kumo.save_settings(self.settings)
            finally:
                os.chdir(cwd)

    def add_dkim_key(self, domain, selector):
        """Generate a DKIM key readable by kumod; returns the PEM"""
        pem, _public = kumo.generate_dkim_key()
        self._write(f"dkim/{domain}/{selector}.key", pem)
        os.chmod(self.base / "dkim" / domain, 0o755)
        return pem

    # -- lifecycle --------------------------------------------------------

    def start(self, timeout=90):
        self.sink = SmtpSink(self.sink_port)
        self.prepare()
        self.render()
        self.start_kumod(timeout=timeout)
        if self.api:
            self.start_api()
        return self

    def start_kumod(self, image=None, timeout=90):
        image = image or pinned_image()
        if subprocess.run([ENGINE, "image", "inspect", image], capture_output=True).returncode:
            subprocess.run([ENGINE, "pull", "-q", image], check=True, capture_output=True)
        out = subprocess.run([
            ENGINE, "run", "--detach", "--network=host",
            "-v", f"{self.base}/kumomta:/opt/kumomta/etc/policy:ro",
            "-v", f"{self.base}/secrets:/opt/kumomta/etc/secrets:ro",
            "-v", f"{self.base}/dkim:/opt/kumomta/etc/dkim:ro",
            "-v", f"{self.base}/tls:/opt/kumomta/etc/tls:ro",
            "-v", f"{self.base}/spool:/var/spool/kumomta",
            "-v", f"{self.base}/logs:/var/log/kumomta",
            image, "/opt/kumomta/sbin/kumod", "--policy", "/opt/kumomta/etc/policy/init.lua",
            "--user", "kumod",
        ], check=True, capture_output=True, text=True)
        self.container = out.stdout.strip()
        end = time.time() + timeout
        while time.time() < end:
            try:
                with smtplib.SMTP("127.0.0.1", self.port, timeout=3) as s:
                    s.noop()
                return self
            except OSError:
                if not self.running():
                    break
                time.sleep(0.5)
        raise RuntimeError("kumod did not start:\n" + self.logs())

    def running(self):
        out = subprocess.run([ENGINE, "inspect", "-f", "{{.State.Running}}", self.container],
                             capture_output=True, text=True)
        return out.stdout.strip() == "true"

    def logs(self):
        if not self.container:
            return ""
        out = subprocess.run([ENGINE, "logs", self.container], capture_output=True, text=True)
        return out.stdout + out.stderr

    def start_api(self):
        """kumomta-api on 127.0.0.1:api_port (kumod has the host network),
        working in the bench directory like in the state directory"""
        import runpy
        from http.server import ThreadingHTTPServer
        self.cwd = os.getcwd()
        os.chdir(self.base)
        os.environ.update(self.env())
        with patch.dict(sys.modules, {"kumomta_ns8": kumo, "kumomta_inbound": inbound,
                                      "agent": MagicMock(), "agent.tasks": MagicMock()}):
            self.api_module = runpy.run_path(str(ROOT / "imageroot/bin/kumomta-api"))
        self.policy_patch = patch.object(kumo, "apply_policy", side_effect=self.bump_epoch)
        self.policy_patch.start()
        self.api_server = ThreadingHTTPServer(("127.0.0.1", self.api_port), self.api_module["Handler"])
        self.api_server.daemon_threads = True
        threading.Thread(target=self.api_server.serve_forever, daemon=True).start()

    def stop(self):
        if self.api_server:
            self.api_server.shutdown()
            self.api_server.server_close()
            self.policy_patch.stop()
        if self.cwd:
            os.chdir(self.cwd)
            for key in ("TCP_PORTS",):
                os.environ.pop(key, None)
        self.stop_kumod()
        if self.sink:
            self.sink.shutdown()
            self.sink.server_close()
        # Spool and logs belong to the kumod user of the container
        subprocess.run([ENGINE, "run", "--rm", "-v", f"{self.base}:/b", "--entrypoint", "rm",
                        pinned_image(), "-rf", "/b/spool", "/b/logs"], capture_output=True)
        shutil.rmtree(self.base, ignore_errors=True)

    def stop_kumod(self, graceful=False):
        if self.container:
            if graceful:
                subprocess.run([ENGINE, "stop", "-t", "30", self.container],
                               check=True, capture_output=True)
            subprocess.run([ENGINE, "rm", "-f", self.container], capture_output=True)
            self.container = None

    def __enter__(self):
        try:
            return self.start()
        except Exception:
            self.stop()
            raise

    def __exit__(self, *exc):
        self.stop()

    # -- helpers ----------------------------------------------------------

    def bump_epoch(self):
        """Re-render the policy files and apply them, like apply_policy()"""
        self.render()
        req = urllib.request.Request(f"http://127.0.0.1:{self.http_port}/api/admin/bump-config-epoch",
                                     method="POST", data=b"")
        auth = base64.b64encode(f"{kumo.API_USER}:{self.api_password}".encode()).decode()
        req.add_header("Authorization", "Basic " + auth)
        urllib.request.urlopen(req, timeout=10).read()

    def send(self, sender, recipients, message):
        """SMTP transaction from 127.0.0.1. Returns {recipient: (code, text)}
        for each RCPT, result["MAIL"] and result["DATA"] (code, text). A
        refused MAIL FROM ends the transaction there."""
        result = {}
        with smtplib.SMTP("127.0.0.1", self.port, timeout=30) as s:
            s.ehlo("client.bench.test")
            code, text = s.mail(sender)
            result["MAIL"] = (code, text.decode(errors="replace"))
            if code >= 300:
                return result
            accepted = []
            for rcpt in recipients:
                code, text = s.rcpt(rcpt)
                result[rcpt] = (code, text.decode(errors="replace"))
                if code < 300:
                    accepted.append(rcpt)
            if accepted:
                code, text = s.data(message.encode() if isinstance(message, str) else message)
                result["DATA"] = (code, text.decode(errors="replace"))
        return result


def message(sender, to, subject="Test", body="Hello", extra_headers=""):
    return (f"From: <{sender}>\r\nTo: <{to}>\r\nSubject: {subject}\r\n"
            f"Message-ID: <{time.time_ns()}@client.bench.test>\r\n"
            f"Date: Mon, 30 Nov 2026 10:00:00 +0000\r\n{extra_headers}\r\n{body}\r\n")


if __name__ == "__main__":
    # Smoke run: an inbound route relayed to the sink
    bench = Bench()
    bench.settings["inbound_routes"] = [{"domain": "example.org", "host": bench.sink_host,
                                         "port": bench.sink_port}]
    with bench:
        print(json.dumps(bench.send("a@sender.test", ["x@example.org"],
                                    message("a@sender.test", "x@example.org"))))
        print(json.dumps(bench.sink.wait(1), indent=1)[:1500])
