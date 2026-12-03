# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# kumomta_ns8.tcp_port_in_use, used by configure-module/01validate: a port
# someone listens on is in use; a port left in TIME_WAIT by closed SMTP
# sessions is not (kumod binds it with SO_REUSEADDR).

from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "imageroot/pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock()}):
    import kumomta_ns8 as kumo


def listener(address):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((address, 0))
    sock.listen()
    return sock


class TcpPortInUseTest(unittest.TestCase):
    def test_listening_on_any_address(self):
        with listener("0.0.0.0") as sock:
            self.assertTrue(kumo.tcp_port_in_use(sock.getsockname()[1]))

    def test_listening_on_loopback_only(self):
        with listener("127.0.0.1") as sock:
            self.assertTrue(kumo.tcp_port_in_use(sock.getsockname()[1]))

    def test_free_port(self):
        with listener("0.0.0.0") as sock:
            port = sock.getsockname()[1]
        self.assertFalse(kumo.tcp_port_in_use(port))

    def test_time_wait_is_free(self):
        # The server side closes first, as kumod does after QUIT: its end
        # of the connection stays in TIME_WAIT on the listening port
        srv = listener("127.0.0.1")
        port = srv.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port))
        conn, _ = srv.accept()
        conn.close()
        client.recv(1)
        client.close()
        srv.close()
        # A plain bind() fails while the TIME_WAIT entry exists
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as plain:
            with self.assertRaises(OSError):
                plain.bind(("0.0.0.0", port))
        self.assertFalse(kumo.tcp_port_in_use(port))


if __name__ == "__main__":
    unittest.main()
