"""Managed inbound Rspamd discovery and scan transport."""

import base64
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
from threading import BoundedSemaphore, Timer
import time

MAX_BYTES = 10 * 1024 * 1024
MAX_REPLY = 4096
ATTEMPT_SECONDS = 4
DISCOVERY = Path("scanner-discovery.json")
BINDINGS = Path("secrets/scanner")
SERVICE = "rspamd-scan"
AV_HEADER = "X-NS8-AV-Mode"
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TLS_NAME_RE = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
MODULE_RE = re.compile(r"rspamd[1-9][0-9]*")
ENVELOPE_HEADERS = ("From", "Rcpt", "Helo", "Hostname", "IP")
SLOTS = BoundedSemaphore(8)
PROBE = (b"From: Scanner test <probe@example.org>\r\nTo: probe@example.net\r\n"
         b"Subject: Scanner connection test\r\n\r\nThis is a connection test.\r\n")
ACTIONS = {
    "no action": "pass", "accept": "pass", "reject": "reject",
    "soft reject": "defer", "greylist": "defer",
    "add header": "reject", "rewrite subject": "reject",
}


def read_json(path, limit=128 * 1024):
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        value = json.loads(data) if len(data) <= limit else None
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def valid_token(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return False
    raw = base64.urlsafe_b64decode(token + "=")
    return base64.urlsafe_b64encode(raw).decode().rstrip("=") == token


def trust_context(ca):
    if ca:
        # Trust only this binding's operator CA when one was supplied.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=ca)
    else:
        context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Require a SAN for the approved DNS name.
    context.hostname_checks_common_name = False
    return context


def binding(uuid):
    if not UUID_RE.fullmatch(uuid):
        return {}
    path = BINDINGS / (uuid + ".json")
    value = read_json(path)
    if (
        value.get("owner") != os.environ.get("MODULE_UUID") or
        not valid_token(value.get("token")) or
        not TLS_NAME_RE.fullmatch(value.get("tls_name", "")) or
        not isinstance(value.get("ca"), str)
    ):
        return {}
    return value


def provision(data):
    """Write credentials only from a node-local administrative command."""
    import kumomta_ns8 as kumo

    uuid, tls_name, token, ca = (data.get(key) for key in ("uuid", "tls_name", "token", "ca"))
    if (not isinstance(uuid, str) or not UUID_RE.fullmatch(uuid) or
            not isinstance(tls_name, str) or not TLS_NAME_RE.fullmatch(tls_name) or
            not valid_token(token) or not isinstance(ca, str) or len(ca) > 65536):
        raise ValueError("invalid scanner binding")
    trust_context(ca)
    BINDINGS.mkdir(mode=0o700, parents=True, exist_ok=True)
    kumo.write_file(BINDINGS / (uuid + ".json"), json.dumps({
        "owner": os.environ["MODULE_UUID"], "tls_name": tls_name, "token": token, "ca": ca,
    }), mode=0o600)


def provider_record(rdb, module, node, uuid):
    record = rdb.hgetall(f"module/{module}/srv/tcp/{SERVICE}")
    if not record:
        return {"state": "unavailable"}
    try:
        host = ipaddress.ip_address(record["host"])
        mesh = ipaddress.ip_address(rdb.hget(f"node/{node}/vpn", "ip_address"))
        port, limit = int(record["port"]), int(record["max_bytes"])
        name, av_mode = record["tls_name"], record["av_mode"]
        if (
            record["module_uuid"] != uuid or record["node"] != node or host != mesh or
            host.is_loopback or host.is_unspecified or host.is_multicast or
            record["version"] != "1" or record["scheme"] != "https" or
            record["path"] != "/checkv2" or record["auth"] != "password-header" or
            not 1 <= port <= 65535 or not 1 <= limit <= MAX_BYTES or
            not TLS_NAME_RE.fullmatch(name) or av_mode not in ("off", "required")
        ):
            return {"state": "identity"}
    except (KeyError, ValueError, TypeError):
        return {"state": "identity"}
    return {"state": "available", "host": str(host), "port": port,
            "max_bytes": limit, "tls_name": name, "av_mode": av_mode}


def discover():
    """Use the cluster inventory to find each provider UUID and WireGuard IP."""
    import agent

    with agent.redis_connect(use_replica=True) as rdb:
        instances = rdb.hgetall("cluster/module_node")
        identities = rdb.hgetall("cluster/module_uuid")
        providers = {}
        for module, node in instances.items():
            uuid = identities.get(module) or ""
            if MODULE_RE.fullmatch(module) and UUID_RE.fullmatch(uuid):
                record = provider_record(rdb, module, node, uuid)
                record["module"] = module
                providers[uuid] = record if uuid not in providers else {"state": "identity"}
        return providers


def refresh(settings):
    """Attest DNS on refresh; the data path always dials the validated address."""
    import kumomta_ns8 as kumo

    if settings["scanner_mode"] == "disabled":
        DISCOVERY.unlink(missing_ok=True)
        return
    endpoints = {}
    providers = discover()
    for uuid in settings["scanner_providers"]:
        endpoint = providers.get(uuid, {"state": "unavailable"})
        if endpoint["state"] == "available":
            try:
                addresses = {ipaddress.ip_address(item[4][0]) for item in
                             socket.getaddrinfo(endpoint["tls_name"] + ".", endpoint["port"],
                                                type=socket.SOCK_STREAM)}
                if addresses != {ipaddress.ip_address(endpoint["host"])}:
                    endpoint = {"state": "identity"}
            except OSError:
                endpoint = {"state": "dns"}
        endpoints[uuid] = endpoint
    kumo.write_file(DISCOVERY, json.dumps({
        "expires": time.time() + 25, "endpoints": endpoints,
    }), mode=0o600)


def snapshot():
    cached = read_json(DISCOVERY)
    return cached["endpoints"] if cached and cached.get("expires", 0) > time.time() else {}


def endpoint_state(settings, endpoint, credentials):
    state = endpoint["state"]
    if state != "available":
        return state
    expected = "required" if settings["scanner_mode"] == "antivirus" else "off"
    if endpoint["av_mode"] != expected:
        return "av_mode"
    if endpoint["max_bytes"] < settings["scanner_max_bytes"]:
        return "size"
    if not credentials:
        return "credential"
    if credentials["tls_name"] != endpoint["tls_name"]:
        return "identity"
    return "available"


def verdict(data):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate verdict field")
        return result

    try:
        view = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(view, dict) or view.get("is_skipped") is not False:
            return "protocol"
        action, score = view.get("action"), view.get("score")
        if type(score) not in (int, float) or not math.isfinite(score) or not isinstance(action, str):
            return "protocol"
        return ACTIONS.get(action, "protocol")
    except (ValueError, OverflowError, RecursionError):
        return "protocol"


def scan_endpoint(endpoint, credentials, raw, envelope, required, deadline):
    """HTTPS to the pinned mesh IP, with verified SNI and no redirect/proxy."""
    label = endpoint["tls_name"]
    conn = http.client.HTTPConnection(label, endpoint["port"])
    try:
        context = trust_context(credentials["ca"])
    except (ValueError, OSError):
        return "tls"
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "retry"
        with socket.create_connection((endpoint["host"], endpoint["port"]), remaining) as peer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "retry"
            with context.wrap_socket(peer, server_hostname=label, do_handshake_on_connect=False) as tls:
                def interrupt():
                    try:
                        tls.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

                timer = Timer(remaining, interrupt)
                timer.start()
                try:
                    tls.do_handshake()
                    conn.sock = tls
                    conn.putrequest("POST", "/checkv2", skip_accept_encoding=True)
                    conn.putheader("Connection", "close")
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(len(raw)))
                    conn.putheader("Password", credentials["token"])
                    for name, value in envelope:
                        conn.putheader(name, value)
                    conn.endheaders(raw)
                    with conn.getresponse() as response:
                        if response.status != 200:
                            # With mandatory AV, Rspamd 1.0.1 maps both an
                            # incomplete inspection and an unavailable engine
                            # to 503. Do not rescan an ambiguous result.
                            if required and response.status == 503:
                                return "incomplete"
                            return {
                                429: "retry", 503: "retry", 401: "auth", 403: "auth",
                                413: "size", 422: "incomplete",
                            }.get(response.status, "protocol")
                        if required and response.headers.get_all(AV_HEADER) != ["required"]:
                            return "av_mode"
                        if (response.headers.get_all("Content-Type") != ["application/json"] or
                                response.headers.get_all("Content-Encoding")):
                            return "protocol"
                        data = response.read(MAX_REPLY + 1)
                        if response.length or len(data) > MAX_REPLY or time.monotonic() >= deadline:
                            return "protocol"
                        return verdict(data)
                finally:
                    timer.cancel()
                    conn.close()
    except ssl.SSLError:
        return "tls"
    except (http.client.RemoteDisconnected, ConnectionError, TimeoutError):
        return "retry"
    except (http.client.HTTPException, ValueError, TypeError):
        return "protocol"
    except OSError:
        return "retry"


def scan(settings, raw, envelope):
    if settings["scanner_mode"] == "disabled":
        return "disabled"
    if not raw or len(raw) > settings["scanner_max_bytes"]:
        return "size"
    endpoints = snapshot()
    deadline = time.monotonic() + 2 * ATTEMPT_SECONDS
    for uuid in settings["scanner_providers"]:
        endpoint = endpoints.get(uuid, {"state": "unavailable"})
        credentials = binding(uuid)
        state = endpoint_state(settings, endpoint, credentials)
        if state == "unavailable":
            continue
        if state != "available":
            return state
        result = scan_endpoint(endpoint, credentials, raw, envelope,
                               settings["scanner_mode"] == "antivirus",
                               min(deadline, time.monotonic() + ATTEMPT_SECONDS))
        if result != "retry":
            return result
    return "unavailable"
