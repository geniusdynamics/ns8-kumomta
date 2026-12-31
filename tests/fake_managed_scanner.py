"""Minimal HTTPS scan fixture, bound to the disposable guest's mesh IP."""

from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import ssl
import sys


class Scanner(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/checkv2":
            self.send_error(404)
            return
        if not compare_digest(self.headers.get("Password", ""), self.server.token):
            self.send_error(401)
            return
        length = int(self.headers["Content-Length"])
        if not 0 < length <= 10485760 or len(self.rfile.read(length)) != length:
            self.send_error(413)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-NS8-AV-Mode", "required")
        self.end_headers()
        self.wfile.write(b'{"action":"no action","score":0,"is_skipped":false}')


def main(host, directory):
    base = Path(directory)
    with HTTPServer((host, 0), Scanner) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(base / "ca.pem", base / "key.pem")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.token = (base / "token").read_text()
        (base / "port").write_text(str(server.server_port))
        server.serve_forever()


if __name__ == "__main__":
    main(*sys.argv[1:])
