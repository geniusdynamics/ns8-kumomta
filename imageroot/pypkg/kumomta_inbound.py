#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

# Inbound store of ns8-kumomta (docs/inbound-api.md), shared by kumomta-api
# and the module actions:
#
# - messages of the "store", "webhook" and "parsedmarc" rules: the raw
#   message in state/inbound/messages/<id>.eml (0600), an index row in
#   SQLite (state/inbound/inbound.db), parsed on demand with the email
#   package; deleted after inbound_retention_days;
# - deliveries: one row per webhook event or report sent to ns8-parsedmarc,
#   retried with back-off by the delivery worker of kumomta-api;
# - counters: messages per rule (max_messages);
# - reverse aliases of the masked addresses (docs/masked-addresses.md):
#   token -> (rule, masked address, contact).
#
# The paths are relative to the working directory: the state directory of
# the module for kumomta-api and the actions.

import base64
import contextlib
import datetime
import email
import email.policy
import email.utils
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.request

STORE_DIR = "inbound"
DB_PATH = os.path.join(STORE_DIR, "inbound.db")
MESSAGES_DIR = os.path.join(STORE_DIR, "messages")
MAX_MESSAGE_BYTES = 50 * 1024 * 1024
MAX_LIST = 500
# Delivery back-off: seconds before attempt n+1; failed after the last one
BACKOFF = [60, 300, 900, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 24 * 3600]
WEBHOOK_TIMEOUT = 15
REVERSE_TOKEN_LENGTH = 16
REVERSE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL,
    received_ts INTEGER NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    tenant TEXT NOT NULL DEFAULT '',
    mail_from TEXT NOT NULL DEFAULT '',
    rcpt_to TEXT NOT NULL DEFAULT '',
    from_addr TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    attachments INTEGER NOT NULL DEFAULT 0,
    spam TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS messages_ts ON messages (received_ts);
CREATE INDEX IF NOT EXISTS messages_rule ON messages (rule_id, received_ts);
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY,
    target TEXT NOT NULL,
    webhook_id TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_code INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    created_ts INTEGER NOT NULL,
    next_attempt_ts INTEGER NOT NULL DEFAULT 0,
    delivered_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries (status, next_attempt_ts);
CREATE INDEX IF NOT EXISTS deliveries_webhook ON deliveries (webhook_id, created_ts);
CREATE TABLE IF NOT EXISTS counters (
    rule_id TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0,
    last_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reverse_aliases (
    token TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    contact TEXT NOT NULL,
    created TEXT NOT NULL,
    last_used TEXT NOT NULL DEFAULT '',
    UNIQUE (rule_id, contact)
);
"""


def utcnow(ts=None):
    ts = time.time() if ts is None else ts
    return datetime.datetime.fromtimestamp(int(ts), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def connect():
    """SQLite connection in autocommit mode (explicit BEGIN for the
    read-modify-write sequences), WAL journal: kumomta-api and the actions
    use the store at the same time"""
    os.makedirs(MESSAGES_DIR, mode=0o700, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(SCHEMA)
        os.chmod(DB_PATH, 0o600)
        yield conn
    finally:
        conn.close()


def new_id(prefix):
    return prefix + secrets.token_hex(8)


def message_path(message_id):
    if not ID_RE.match(message_id or ""):
        raise ValueError("invalid message id")
    return os.path.join(MESSAGES_DIR, message_id + ".eml")


# --------------------------------------------------------------------------
# Parsing (untrusted content: never executed, HTML returned as text)
# --------------------------------------------------------------------------

def parse(raw):
    return email.message_from_bytes(raw, policy=email.policy.default)


def _addresses(msg, name):
    values = msg.get_all(name) or []
    return [addr for _, addr in email.utils.getaddresses([str(v) for v in values]) if addr]


def _header(msg, name):
    try:
        value = msg.get(name)
    except Exception:
        return ""
    return str(value or "").strip()


def _attachment_parts(msg):
    """(index, part) of the attachments: parts with a file name or an
    attachment disposition"""
    found = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        if part.get_filename() or disposition == "attachment":
            found.append(part)
    return list(enumerate(found))


def _part_bytes(part):
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    return payload or b""


def _body(msg, subtype):
    try:
        part = msg.get_body(preferencelist=(subtype,))
    except Exception:
        part = None
    if part is None:
        return ""
    try:
        return part.get_content()
    except Exception:
        return _part_bytes(part).decode("utf-8", errors="replace")


QUOTE_INTRO = re.compile(r"^(On .{4,200}wrote:|Le .{4,200}a écrit\s?:|-----\s*Original Message\s*-----)\s*$",
                         re.IGNORECASE)


def reply_only(text):
    """The text without the quoted history of a reply: lines up to the
    first "On ... wrote:" introduction or quoted (">") block"""
    kept = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if QUOTE_INTRO.match(stripped) or stripped.startswith(">"):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def summary_fields(raw):
    """Index fields of a raw message"""
    msg = parse(raw)
    sender = _addresses(msg, "From")
    return {
        "from_addr": sender[0] if sender else "",
        "subject": _header(msg, "Subject")[:998],
        "attachments": len(_attachment_parts(msg)),
    }


def detail(raw, max_attachment_bytes):
    """Parsed message: addresses, date, bodies, headers, authentication
    results, attachment list (bytes through attachment())"""
    msg = parse(raw)
    text = _body(msg, "plain")
    attachments = []
    for index, part in _attachment_parts(msg):
        size = len(_part_bytes(part))
        attachments.append({
            "index": index,
            "filename": str(part.get_filename() or f"attachment-{index}"),
            "content_type": part.get_content_type(),
            "size": size,
            "stored": size <= max_attachment_bytes,
        })
    headers = []
    for name, value in msg.raw_items():
        headers.append([name, re.sub(r"\r?\n[ \t]+", " ", str(value)).strip()])
    return {
        "from": (_addresses(msg, "From") or [""])[0],
        "to": _addresses(msg, "To"),
        "cc": _addresses(msg, "Cc"),
        "reply_to": (_addresses(msg, "Reply-To") or [""])[0],
        "subject": _header(msg, "Subject"),
        "date": _header(msg, "Date"),
        "message_id_header": _header(msg, "Message-ID"),
        "text": text,
        "text_reply_only": reply_only(text),
        "html": _body(msg, "html"),
        "headers": headers,
        "authentication": _header(msg, "Authentication-Results"),
        "attachments": attachments,
    }


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------

MESSAGE_FIELDS = ("id", "received_at", "rule_id", "action", "owner", "tenant", "mail_from", "rcpt_to",
                  "from_addr", "subject", "size", "attachments", "spam")


def _message_view(row):
    view = {k: row[k] for k in MESSAGE_FIELDS}
    view["from"] = view.pop("from_addr")
    return view


def store_message(raw, rule_id="", action="", owner="", tenant="", mail_from="", rcpt_to="", spam=""):
    """Store a raw message and index it. Returns its view"""
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError("message too large")
    message_id = new_id("m")
    fields = summary_fields(raw)
    path = message_path(message_id)
    os.makedirs(MESSAGES_DIR, mode=0o700, exist_ok=True)
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fp:
        fp.write(raw)
    os.replace(path + ".tmp", path)
    now = time.time()
    row = {"id": message_id, "received_at": utcnow(now), "received_ts": int(now), "rule_id": rule_id,
           "action": action, "owner": owner, "tenant": tenant, "mail_from": mail_from, "rcpt_to": rcpt_to,
           "from_addr": fields["from_addr"], "subject": fields["subject"], "size": len(raw),
           "attachments": fields["attachments"], "spam": spam}
    with connect() as conn:
        conn.execute(f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))
    return _message_view(row)


def get_message(message_id, owner=None):
    """Index row view of a message, or None (or not the owner's)"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    if not row or (owner is not None and row["owner"] != owner):
        return None
    return _message_view(row)


def raw_message(message_id):
    with open(message_path(message_id), "rb") as fp:
        return fp.read()


def message_detail(message_id, max_attachment_bytes, owner=None):
    view = get_message(message_id, owner)
    if not view:
        return None
    try:
        raw = raw_message(message_id)
    except FileNotFoundError:
        return None
    view.update(detail(raw, max_attachment_bytes))
    return view


def attachment(message_id, index, max_attachment_bytes, owner=None):
    """(filename, content type, bytes) of a stored attachment, or None"""
    if not get_message(message_id, owner):
        return None
    try:
        msg = parse(raw_message(message_id))
    except FileNotFoundError:
        return None
    for i, part in _attachment_parts(msg):
        if i == index:
            data = _part_bytes(part)
            if len(data) > max_attachment_bytes:
                return None
            return str(part.get_filename() or f"attachment-{i}"), part.get_content_type(), data
    return None


def list_messages(rule_id=None, owner=None, limit=50, before=None):
    """(views, total) newest first; before: a message id for paging"""
    limit = max(1, min(int(limit or 50), MAX_LIST))
    where, args = [], []
    if rule_id:
        where.append("rule_id = ?")
        args.append(rule_id)
    if owner is not None:
        where.append("owner = ?")
        args.append(owner)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM messages" + clause, args).fetchone()[0]
        page_where, page_args = list(where), list(args)
        if before:
            ref = conn.execute("SELECT received_ts, id FROM messages WHERE id = ?", (before,)).fetchone()
            if ref:
                page_where.append("(received_ts < ? OR (received_ts = ? AND id < ?))")
                page_args += [ref["received_ts"], ref["received_ts"], ref["id"]]
        page_clause = (" WHERE " + " AND ".join(page_where)) if page_where else ""
        rows = conn.execute("SELECT * FROM messages" + page_clause +
                            " ORDER BY received_ts DESC, id DESC LIMIT ?", page_args + [limit]).fetchall()
    return [_message_view(r) for r in rows], total


def delete_message(message_id, owner=None):
    """True if the message existed (and was the owner's) and is deleted"""
    if not get_message(message_id, owner):
        return False
    with connect() as conn:
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        conn.execute("DELETE FROM deliveries WHERE message_id = ? AND status != 'pending'", (message_id,))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(message_path(message_id))
    return True


def purge(retention_days, now=None):
    """Delete the messages older than the retention and their finished
    deliveries. Returns the number of messages deleted"""
    now = time.time() if now is None else now
    limit = int(now - max(1, int(retention_days)) * 86400)
    with connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM messages WHERE received_ts < ?", (limit,))]
        for message_id in ids:
            conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            with contextlib.suppress(FileNotFoundError):
                os.unlink(message_path(message_id))
        conn.execute("DELETE FROM deliveries WHERE created_ts < ? AND status != 'pending'", (limit,))
    return len(ids)


def stats():
    with connect() as conn:
        return {"stored_messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]}


# --------------------------------------------------------------------------
# Counters and reverse aliases
# --------------------------------------------------------------------------

def hit(rule_id):
    """Count one message of a rule. Returns the new count"""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO counters (rule_id, count, last_at) VALUES (?, 1, ?) "
                     "ON CONFLICT(rule_id) DO UPDATE SET count = count + 1, last_at = excluded.last_at",
                     (rule_id, utcnow()))
        count = conn.execute("SELECT count FROM counters WHERE rule_id = ?", (rule_id,)).fetchone()[0]
        conn.execute("COMMIT")
    return count


def counters():
    """{rule id: (count, last message time)}"""
    with connect() as conn:
        return {r["rule_id"]: (r["count"], r["last_at"]) for r in conn.execute("SELECT * FROM counters")}


def forget_rule(rule_id):
    """Counter and reverse aliases of a removed rule"""
    with connect() as conn:
        conn.execute("DELETE FROM counters WHERE rule_id = ?", (rule_id,))
        conn.execute("DELETE FROM reverse_aliases WHERE rule_id = ?", (rule_id,))


def reverse_alias(rule_id, alias, contact):
    """Token of the reverse alias of (masked address, contact): the same
    contact keeps the same token, so a conversation stays in one thread"""
    contact = contact.strip()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT token FROM reverse_aliases WHERE rule_id = ? AND lower(contact) = lower(?)",
                           (rule_id, contact)).fetchone()
        if row:
            token = row["token"]
            conn.execute("UPDATE reverse_aliases SET alias = ? WHERE token = ?", (alias, token))
        else:
            token = "".join(secrets.choice(REVERSE_ALPHABET) for _ in range(REVERSE_TOKEN_LENGTH))
            conn.execute("INSERT INTO reverse_aliases (token, rule_id, alias, contact, created) "
                         "VALUES (?, ?, ?, ?, ?)", (token, rule_id, alias, contact, utcnow()))
        conn.execute("COMMIT")
    return token


def lookup_reverse(token, touch=False):
    """{token, rule_id, alias, contact} of a reverse alias, or None"""
    token = (token or "").lower()
    if not re.match(r"^[a-z0-9]{8,32}$", token):
        return None
    with connect() as conn:
        row = conn.execute("SELECT * FROM reverse_aliases WHERE token = ?", (token,)).fetchone()
        if row and touch:
            conn.execute("UPDATE reverse_aliases SET last_used = ? WHERE token = ?", (utcnow(), token))
    return dict(row) if row else None


# --------------------------------------------------------------------------
# Deliveries: webhook events and reports for ns8-parsedmarc
# --------------------------------------------------------------------------

DELIVERY_FIELDS = ("id", "target", "webhook_id", "message_id", "owner", "event", "status", "attempts",
                   "last_code", "last_error", "created", "delivered_at")


def _delivery_view(row):
    view = {k: row[k] for k in DELIVERY_FIELDS}
    view["next_attempt_at"] = utcnow(row["next_attempt_ts"]) if row["status"] == "pending" else ""
    return view


def create_delivery(target, message_id, owner="", webhook_id="", event="inbound.received"):
    now = time.time()
    row = {"id": new_id("e"), "target": target, "webhook_id": webhook_id, "message_id": message_id,
           "owner": owner, "event": event, "status": "pending", "created": utcnow(now),
           "created_ts": int(now), "next_attempt_ts": int(now)}
    with connect() as conn:
        conn.execute(f"INSERT INTO deliveries ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))
    return row["id"]


def get_delivery(delivery_id, owner=None):
    with connect() as conn:
        row = conn.execute("SELECT * FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
    if not row or (owner is not None and row["owner"] != owner):
        return None
    return _delivery_view(row)


def list_deliveries(webhook_id=None, owner=None, limit=100, target=None):
    limit = max(1, min(int(limit or 100), MAX_LIST))
    where, args = [], []
    if webhook_id:
        where.append("webhook_id = ?")
        args.append(webhook_id)
    if owner is not None:
        where.append("owner = ?")
        args.append(owner)
    if target:
        where.append("target = ?")
        args.append(target)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM deliveries" + clause + " ORDER BY created_ts DESC, id DESC LIMIT ?",
                            args + [limit]).fetchall()
    return [_delivery_view(r) for r in rows]


def replay(delivery_id, owner=None):
    """Schedule a delivery again now (any status). Returns its view or None"""
    if not get_delivery(delivery_id, owner):
        return None
    with connect() as conn:
        conn.execute("UPDATE deliveries SET status = 'pending', next_attempt_ts = ?, attempts = 0 "
                     "WHERE id = ?", (int(time.time()), delivery_id))
    return get_delivery(delivery_id)


def due_deliveries(now=None, limit=50):
    now = time.time() if now is None else now
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM deliveries WHERE status = 'pending' AND next_attempt_ts <= ? "
            "ORDER BY next_attempt_ts LIMIT ?", (int(now), limit))]


def record_attempt(delivery_id, ok, code=0, error="", now=None):
    """Result of one attempt: delivered, retried later, or failed after the
    last back-off step"""
    now = time.time() if now is None else now
    with connect() as conn:
        row = conn.execute("SELECT attempts FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
        if not row:
            return
        attempts = row["attempts"] + 1
        if ok:
            conn.execute("UPDATE deliveries SET status = 'delivered', attempts = ?, last_code = ?, "
                         "last_error = '', delivered_at = ? WHERE id = ?",
                         (attempts, code, utcnow(now), delivery_id))
        elif attempts > len(BACKOFF):
            conn.execute("UPDATE deliveries SET status = 'failed', attempts = ?, last_code = ?, "
                         "last_error = ? WHERE id = ?", (attempts, code, str(error)[:500], delivery_id))
        else:
            conn.execute("UPDATE deliveries SET attempts = ?, last_code = ?, last_error = ?, "
                         "next_attempt_ts = ? WHERE id = ?",
                         (attempts, code, str(error)[:500], int(now + BACKOFF[attempts - 1]), delivery_id))


def last_webhook_status():
    """{webhook id: (status, time)} of the latest delivery of each webhook"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT d.webhook_id, d.status, d.created FROM deliveries d JOIN ("
            " SELECT webhook_id, MAX(created_ts) AS ts FROM deliveries WHERE webhook_id != '' "
            " GROUP BY webhook_id) l ON d.webhook_id = l.webhook_id AND d.created_ts = l.ts").fetchall()
    return {r["webhook_id"]: (r["status"], r["created"]) for r in rows}


def signature_header(secret, body, ts=None):
    """X-KumoMTA-Signature value: t=<unix time>,v1=<hex HMAC-SHA256 of
    "<t>.<body>">, the scheme of the delivery webhook (docs/webhooks.md)"""
    ts = int(time.time()) if ts is None else int(ts)
    mac = hmac.new(secret.encode(), str(ts).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def event_body(delivery, message, max_attachment_bytes):
    """JSON body of an inbound webhook event"""
    data = dict(message)
    data.pop("headers", None)
    data["message_id"] = data.pop("id")
    data["headers"] = message.get("headers", [])
    for item in data.get("attachments", []):
        item["stored"] = item["size"] <= max_attachment_bytes
    payload = {"id": delivery["id"], "type": delivery["event"], "created": delivery["created"], "data": data}
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()


def post_webhook(url, secret, body, timeout=WEBHOOK_TIMEOUT):
    """(ok, HTTP status, error). 2xx is a success"""
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": "ns8-kumomta-inbound",
        "X-KumoMTA-Signature": signature_header(secret, body),
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300, response.status, ""
    except urllib.error.HTTPError as ex:
        return False, ex.code, f"HTTP {ex.code}"
    except (urllib.error.URLError, OSError, ValueError) as ex:
        return False, 0, str(getattr(ex, "reason", ex))


def process_deliveries(settings, read_secret, send_report, now=None):
    """One pass of the delivery worker over the due deliveries.
    read_secret(name) returns a module secret; send_report(module, raw)
    sends a report to ns8-parsedmarc and returns (ok, error). Returns the
    number of attempts made"""
    max_bytes = int(settings.get("inbound_max_attachment_mb") or 10) * 1024 * 1024
    hooks = {w["id"]: w for w in settings.get("inbound_webhooks", [])}
    made = 0
    for row in due_deliveries(now):
        made += 1
        if row["target"] == "webhook":
            hook = hooks.get(row["webhook_id"])
            if not hook or not hook.get("enabled", True):
                record_attempt(row["id"], False, 0, "webhook endpoint removed or disabled", now)
                continue
            message = message_detail(row["message_id"], max_bytes)
            if not message:
                record_attempt(row["id"], False, 0, "message deleted", now)
                continue
            secret = read_secret(f"inbound_webhook_{hook['id']}")
            ok, code, error = post_webhook(hook["url"], secret, event_body(row, message, max_bytes))
            record_attempt(row["id"], ok, code, error, now)
        elif row["target"] == "parsedmarc":
            module = settings.get("parsedmarc_module") or ""
            if not module:
                record_attempt(row["id"], False, 0, "no parsedmarc_module", now)
                continue
            try:
                raw = raw_message(row["message_id"])
            except (FileNotFoundError, ValueError):
                record_attempt(row["id"], False, 0, "message deleted", now)
                continue
            ok, error = send_report(module, raw)
            record_attempt(row["id"], ok, 0, error, now)
        else:
            record_attempt(row["id"], False, 0, "unknown target", now)
    return made


def report_payload(raw):
    """Input of the import-reports action of ns8-parsedmarc"""
    return {"messages": [base64.b64encode(raw).decode()]}
