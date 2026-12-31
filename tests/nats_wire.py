# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

"""A NATS server with JetStream in Docker and a minimal client of the NATS
wire protocol (CONNECT, PUB with reply, MSG), enough to create a stream and
read its messages through the JetStream API. Used by
tests/test_events_policy.py, so that the test needs no NATS library."""

import base64
import json
import os
import re
import socket
import subprocess
import tempfile
import time

# The image of ns8-nats (docs/events.md)
NATS_IMAGE = "docker.io/library/nats:2.15.3-alpine3.22"
ENGINE = os.environ.get("KUMOD_BENCH_ENGINE", "docker")


class NatsServer:
    """nats-server -js on 127.0.0.1:port (host network), one account with
    the users {name: password}"""

    def __init__(self, port, users):
        self.port = port
        self.users = users
        self.container = None
        self.dir = tempfile.mkdtemp(prefix="nats-bench-")

    def start(self, timeout=30):
        users = ", ".join(f'{{user: "{u}", password: "{p}"}}' for u, p in self.users.items())
        conf = (f"listen: 127.0.0.1:{self.port}\n"
                "jetstream { store_dir: /tmp/js }\n"
                f"accounts {{ A {{ jetstream: enabled, users: [{users}] }} }}\n")
        with open(os.path.join(self.dir, "nats.conf"), "w") as fp:
            fp.write(conf)
        os.chmod(self.dir, 0o755)
        os.chmod(os.path.join(self.dir, "nats.conf"), 0o644)
        if subprocess.run([ENGINE, "image", "inspect", NATS_IMAGE], capture_output=True).returncode:
            subprocess.run([ENGINE, "pull", "-q", NATS_IMAGE], check=True, capture_output=True)
        out = subprocess.run([ENGINE, "run", "--detach", "--network=host", "-v", f"{self.dir}:/etc/nb:ro",
                              NATS_IMAGE, "-c", "/etc/nb/nats.conf"], check=True, capture_output=True, text=True)
        self.container = out.stdout.strip()
        end = time.time() + timeout
        while time.time() < end:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return self
            except OSError:
                time.sleep(0.3)
        raise RuntimeError("nats-server did not start: " + self.logs())

    def logs(self):
        if not self.container:
            return ""
        out = subprocess.run([ENGINE, "logs", self.container], capture_output=True, text=True)
        return out.stdout + out.stderr

    def stop(self):
        if self.container:
            subprocess.run([ENGINE, "rm", "-f", self.container], capture_output=True)
            self.container = None


class NatsClient:
    def __init__(self, port, user, password, timeout=10):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.buf = b""
        self.sid = 0
        self._line()  # INFO
        connect = {"verbose": False, "pedantic": False, "user": user, "pass": password,
                   "headers": True, "no_responders": True, "protocol": 1}
        self.sock.sendall(b"CONNECT " + json.dumps(connect).encode() + b"\r\nPING\r\n")
        while True:
            line = self._line()
            if line.startswith(b"-ERR"):
                raise RuntimeError(line.decode())
            if line == b"PONG":
                break

    def _line(self):
        while b"\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("connection closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

    def _read(self, size):
        while len(self.buf) < size + 2:
            self.buf += self.sock.recv(65536)
        data, self.buf = self.buf[:size], self.buf[size + 2:]
        return data

    def request(self, subject, payload):
        self.sid += 1
        inbox = f"_INBOX.t{self.sid}"
        body = json.dumps(payload).encode()
        self.sock.sendall(f"SUB {inbox} {self.sid}\r\nPUB {subject} {inbox} {len(body)}\r\n".encode()
                          + body + b"\r\n")
        while True:
            line = self._line()
            if line == b"PING":
                self.sock.sendall(b"PONG\r\n")
                continue
            if line.startswith(b"-ERR"):
                raise RuntimeError(line.decode())
            if line.startswith(b"MSG "):
                size = int(line.split()[-1])
                return json.loads(self._read(size) or b"{}")
            if line.startswith(b"HMSG "):
                parts = line.split()
                hsize, size = int(parts[-2]), int(parts[-1])
                data = self._read(size)
                body = data[hsize:]
                if not body:
                    raise RuntimeError("no responders: " + data[:hsize].decode(errors="replace"))
                return json.loads(body)

    def create_stream(self, name, subjects):
        return self.request(f"$JS.API.STREAM.CREATE.{name}", {"name": name, "subjects": subjects,
                                                               "storage": "file"})

    def stream_messages(self, name):
        """[(subject, headers text, payload bytes)] of the stream"""
        info = self.request(f"$JS.API.STREAM.INFO.{name}", {})
        last = info.get("state", {}).get("last_seq", 0)
        found = []
        for seq in range(1, last + 1):
            out = self.request(f"$JS.API.STREAM.MSG.GET.{name}", {"seq": seq})
            msg = out.get("message")
            if not msg:
                continue
            headers = base64.b64decode(msg.get("hdrs") or "").decode(errors="replace")
            found.append((msg["subject"], headers, base64.b64decode(msg.get("data") or "")))
        return found

    def close(self):
        self.sock.close()


def header(headers, name):
    match = re.search(rf"^{re.escape(name)}:\s*(.*?)\r?$", headers, re.M | re.I)
    return match.group(1) if match else None
