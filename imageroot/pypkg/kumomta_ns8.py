#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Shared code of the ns8-kumomta actions.

The settings live in state/settings.json (no secrets). configure-module
renders them into the KumoMTA policy directory (state/kumomta, mounted on
/opt/kumomta/etc/policy): init.lua and the TOML data files read by it.
Secrets live in 0600 files under state/secrets and state/openbao.env.
"""

import base64
import copy
import datetime
import errno
import fcntl
import hmac
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import string
import subprocess
import sys
import time
import urllib.error
import urllib.request

import agent
import openbao_client

# Paths, relative to the state directory (the working directory of the
# actions and of the systemd units)
SETTINGS_FILE = "settings.json"
CONFIG_DIR = "kumomta"          # -> /opt/kumomta/etc/policy
SECRETS_DIR = "secrets"         # -> /opt/kumomta/etc/secrets
DKIM_DIR = "dkim"               # -> /opt/kumomta/etc/dkim
TLS_DIR = "tls"                 # -> /opt/kumomta/etc/tls
OPENBAO_ENV = "openbao.env"     # pasted VAULT_ADDR and VAULT_TOKEN (0600)
KUMOD_OPENBAO_ENV = "openbao-kumod.env"  # effective ones, EnvironmentFile of kumomta.service
API_ENV = "secrets/api.env"     # credentials of the local HTTP API
RESTART_STAMP = ".init-hash"    # hash of the settings read only at startup
WARNINGS_FILE = ".configure-warnings.json"  # configure-module output
CLUSTER_DIR = "cluster"         # cluster state, no secrets
CLUSTER_STATE = "cluster/state.json"        # mode, reason, endpoints
CLUSTER_STORE = "cluster/store.json"        # store endpoint and user name
CLUSTER_PASSWORD = "cluster_redis_password"  # under state/secrets, 0600
TSA_STAMP = ".tsa-hash"         # hash of tsa_init.lua: a change restarts tsa-daemon

# Paths inside the container
C_POLICY = "/opt/kumomta/etc/policy"
C_SECRETS = "/opt/kumomta/etc/secrets"
C_DKIM = "/opt/kumomta/etc/dkim"
C_TLS = "/opt/kumomta/etc/tls"

API_USER = "ns8-admin"
METRICS_USER = "metrics"
RESERVED_NAMES = [API_USER, METRICS_USER]
SETTINGS_LOCK = ".settings.lock"
# inbound: inbound webhooks; aliases: address rules and destinations;
# messages: stored inbound messages (docs/inbound-api.md)
INTEGRATION_SCOPES = ["inject", "smtp", "domains", "inbound", "aliases", "messages"]
DOMAIN_STATUSES = ["pending", "verified", "failed"]
RETURN_PATH_PREFIX = "bounces"   # <prefix>.<domain> CNAME <bounce_domain>

SMARTHOST_TLS = {
    "required": "Required",
    "required_insecure": "RequiredInsecure",
    "opportunistic": "OpportunisticInsecure",
    "disabled": "Disabled",
}

WEBHOOK_RECORD_TYPES = ["Reception", "Delivery", "Bounce", "TransientFailure",
                        "Expiration", "AdminBounce", "OOB", "Feedback", "Rejection"]

# Ports of the other mail modules of NS8: kumomta refuses to share them
MAIL_MODULE_PORTS = {
    "mail": [25, 110, 143, 465, 587, 993, 995, 4190],
    "mailcow": [25, 110, 143, 465, 587, 993, 995, 4190],
    "postal": [2525, 2143],
}

DEFAULTS = {
    "hostname": "",
    "lets_encrypt": False,
    "inbound_enabled": True,
    "inbound_port": 25,
    "submission_enabled": True,
    "submission_port": 587,
    "max_message_size": 25,           # MiB
    "relay_networks": [],
    "cluster_relay": True,
    # Relay without SMTP AUTH from the loopback (127.0.0.0/8, ::1) of the
    # node: other services of the host can send through the MTA
    "trust_loopback": True,
    "smtp_users": [],                 # names only, hashes in secrets
    "domains": [],                    # [{domain, selector}]
    "inbound_routes": [],             # [{domain, host, port}]
    "smarthost_enabled": False,
    "smarthost_host": "",
    "smarthost_port": 587,
    "smarthost_tls": "required",
    "smarthost_username": "",
    "shaping": [],                    # [{domain, connection_limit, max_message_rate, max_deliveries_per_connection}]
    "retry_interval": "20m",
    "max_age": "5d",
    "webhook_enabled": False,
    "webhook_url": "",
    "webhook_record_types": ["Delivery", "Bounce", "TransientFailure", "Expiration", "OOB", "Feedback"],
    "vault_enabled": False,
    "vault_address": "",
    "vault_mount": "secret",
    "vault_path": "kumomta",
    "vault_key": "",
    # How the module authenticates to OpenBao: "token" (pasted by the
    # administrator) or "provisioned" (its own token from the
    # ns8-openbao instance vault_provider, docs/openbao.md)
    "vault_auth": "token",
    "vault_provider": "",
    "metrics_host": "",
    "metrics_allowlist": [],
    # Metrics route reachable from the internet; off limits it to private
    # networks, the cluster network and metrics_allowlist
    "metrics_public": True,
    # Testing: accept and discard every outbound message (no delivery)
    "sink_enabled": False,
    # Sending platforms: integration credentials (hashes in secrets),
    # HTTPS API host name, sending domain policy
    "integrations": [],               # [{name, tenant, tenant_prefix, scopes, max_message_rate, max_domains}]
    "tenant_policies": {},
    "guarded_integrations": [],
    "sandbox_ips": [],
    "suppression_url": "",
    "rspamd_url": "",
    "api_host": "",
    "api_allowlist": [],
    "require_verified_domains": True,
    "spf_include": "",                # SPF mechanism to suggest, default a:<hostname>
    "bounce_domain": "",              # return path / OOB / FBL domain, empty disables
    # Multi-node cluster (docs/cluster.md): every instance is a peer. A
    # shared throttle store makes the throttles and connection limits
    # global: "none" (standalone, default), "valkey" (an ns8-valkey
    # instance, credentials from its grant-client action) or "manual" (any
    # Redis or Valkey, single node or Redis Cluster)
    "cluster_store": "none",
    "cluster_valkey": "",
    "cluster_redis_nodes": [],        # manual: redis:// or rediss:// URLs, no password
    "cluster_redis_username": "",
    "cluster_redis_cluster": False,   # manual: Redis Cluster protocol with one URL
    # Traffic shaping automation daemon (tsa-daemon) of this instance; in a
    # cluster: this instance is a designated TSA host
    "tsa_enabled": False,
    # Sending IPs (egress sources of the default pool) with their limits,
    # see SENDING_IP_FIELDS. Empty: the address of the default route, no
    # per-IP limits (as before)
    "sending_ips": [],
    # Non-secret markers of the write-only secrets
    "smarthost_password_set": False,
    "webhook_token_set": False,
    "metrics_password_set": False,
    "webhook_signing_secret_set": False,
    "cluster_redis_password_set": False,
    # Forwarding (docs/inbound-routing.md): domain of the rewritten (SRS)
    # envelope senders, empty disables forwarding; sending domain whose
    # DKIM key seals forwarded messages with ARC, empty for no seal; hop
    # limit of a forwarded message (Received headers)
    "srs_domain": "",
    "forward_arc_domain": "",
    "forward_max_received": 25,
    # Masked addresses (docs/masked-addresses.md): domain of the reverse
    # aliases the senders see; a sending domain (its DKIM key signs the
    # rewritten messages). Empty disables reply-through
    "reply_domain": "",
    # Inbound email API (docs/inbound-api.md): retention of the stored
    # messages, largest attachment served, Rspamd scan of inbound mail
    # (rspamd_url of the submission guardrails)
    "inbound_retention_days": 30,
    "inbound_max_attachment_mb": 10,
    "inbound_spam_check": False,
    "scanner_mode": "disabled",
    "scanner_providers": [],
    "scanner_max_bytes": 10485760,
    # ns8-parsedmarc (docs/parsedmarc.md): report addresses of the DNS
    # records, instance that receives the reports of "parsedmarc" rules
    "dmarc_reports_address": "",
    "tls_reports_address": "",
    "parsedmarc_module": "",
    # Write the DNS records of the sending domains through ns8-dnshelper
    # (bin/publish-dns-records, dns-records.timer)
    "dns_publish": False,
    # Event streaming of the log records (docs/events.md, kumomta_events):
    # off, nimble (ns8-nats) or ultimate (ns8-nats and ns8-kafka). Empty
    # events_nats_types: every type (nimble), the real-time triggers
    # (ultimate). bridged: the NATS stream is copied to Kafka by ns8-kafka,
    # this module holds no Kafka credentials
    "events_mode": "off",
    "events_nats": "",
    "events_nats_types": [],
    "events_nats_max_age_hours": 168,
    "events_kafka": "",
    "events_kafka_mode": "bridged",
    "events_kafka_topic": "kumomta.logs",
    "events_kafka_retention_hours": 720,
}

# Settings managed by their own actions (and later the HTTPS API), never by
# configure-module: a page saving other settings, a restore or a clone
# leaves them as they are
MANAGED_DEFAULTS = {
    # [{id, domain, match, local_part, action, destinations, enabled,
    #   expires_at, label, owner, tenant, created}]
    "inbound_rules": [],
    # [{id, address, status, owner, created, verified_at, token_sha256,
    #   token_expires}]: the token hash never leaves settings.json
    "forward_destinations": [],
    # [{id, url, owner, description, enabled, created}]: the signing
    # secret is a 0600 file, secrets/inbound_webhook_<id>
    "inbound_webhooks": [],
}

# configure-module fields that are secrets: written to state/secrets or
# OpenBao, never returned
SECRET_FIELDS = ["smarthost_password", "webhook_token", "vault_token", "metrics_password",
                 "webhook_signing_secret", "cluster_redis_password"]

# Destination providers of the per-IP overrides: the provider blocks of the
# KumoMTA default shaping.toml (policy-extras), matched by their MX names
PROVIDER_PRESETS = {
    "google": "Gmail and Google Workspace",
    "outlook": "Outlook.com and Hotmail",
    "office365": "Microsoft 365",
    "yahoo": "Yahoo and AOL",
    "apple": "iCloud",
}
LIMIT_FIELDS = ["per_minute", "per_hour", "per_day", "max_connections"]
PERIODS = {"per_minute": "min", "per_hour": "h", "per_day": "d"}

RATE_RE = re.compile(r"^[0-9]+/(s|sec|second|m|min|minute|h|hr|hour|d|day)$")
DURATION_RE = re.compile(r"^([0-9]+) ?(s|sec|secs|seconds|m|min|mins|minutes|h|hr|hrs|hours|d|day|days|w|week|weeks)$")
HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
DOMAIN_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
SELECTOR_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,128}$")
INTEGRATION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9-]*[0-9]+$")
# A store URL never carries credentials: the password is a 0600 file
REDIS_URL_RE = re.compile(r"^rediss?://(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+)(:[0-9]{1,5})?(/[0-9]{0,2})?$")
TENANT_RE = re.compile(r"^[A-Za-z0-9._-]{0,64}$")


def integration_tenant_allowed(integ, tenant):
    """True if a multi-tenant credential (no fixed tenant) may use this
    tenant label: valid syntax, and within its tenant_prefix if any. A
    credential with a fixed tenant may use only that one."""
    if not tenant or not TENANT_RE.match(tenant):
        return False
    fixed = integ.get("tenant") or ""
    if fixed:
        return tenant == fixed
    return tenant.startswith(integ.get("tenant_prefix") or "")


def sending_pool_members(settings, sources):
    """Keep sandbox IPs out of the default pool."""
    sandbox = {source_name(settings, ip) for ip in settings["sandbox_ips"]}
    pools = {"default": {name: entry for name, entry in sources.items() if name not in sandbox},
             "ns8-paused": {}}
    if sandbox:
        pools["sandbox"] = {name: entry for name, entry in sources.items() if name in sandbox}
    return pools


def submission_guard_errors(settings):
    """Check relationships across both new and existing settings."""
    integrations = {entry["name"]: entry for entry in settings["integrations"]}
    for name in settings["guarded_integrations"]:
        entry = integrations.get(name)
        if not entry or not set(entry.get("scopes", ())) & {"inject", "smtp"}:
            yield "guarded_integrations", name, "submission_integration_required"
        elif not (entry.get("tenant") or entry.get("tenant_prefix")):
            yield "guarded_integrations", name, "tenant_or_prefix_required"

    sandbox = set(settings["sandbox_ips"])
    addresses = {(ip.get("address") or "").strip() for ip in settings["sending_ips"]}
    if sandbox:
        if "" in addresses or not sandbox < addresses:
            yield "sandbox_ips", "", "sandbox_requires_separate_explicit_ips"
        if settings["smarthost_enabled"]:
            yield "sandbox_ips", "", "sandbox_requires_direct_delivery"
        # Reject alternate textual spellings of the same address across pools.
        try:
            canonical = {ipaddress.ip_address(ip) for ip in addresses}
        except ValueError:
            pass  # sending_ips validation reports malformed addresses
        else:
            if len(canonical) != len(addresses):
                yield "sandbox_ips", "", "sandbox_requires_unique_addresses"
    if not sandbox:
        for tenant, policy in settings["tenant_policies"].items():
            if policy.get("pool") == "sandbox":
                yield "tenant_policies", tenant, "sandbox_ips_required"


def log(message):
    print(message, file=sys.stderr)


# --------------------------------------------------------------------------
# Settings and secrets
# --------------------------------------------------------------------------

def load_settings():
    settings = copy.deepcopy(DEFAULTS)
    settings.update(copy.deepcopy(MANAGED_DEFAULTS))
    try:
        with open(SETTINGS_FILE) as fp:
            settings.update(json.load(fp))
    except FileNotFoundError:
        pass
    # Older configure-module accepted zero, which the December runtime
    # refuses. Recover legacy queues with the default, without changing
    # their on-disk data. Explicitly submitting zero still fails validation.
    retry = DURATION_RE.fullmatch(settings["retry_interval"])
    if retry and not retry[1].strip("0"):
        settings["retry_interval"] = DEFAULTS["retry_interval"]
    return settings


def save_settings(settings):
    write_file(SETTINGS_FILE, json.dumps(settings, indent=2, sort_keys=True) + "\n", 0o644)


def settings_lock():
    """Exclusive lock of the settings (configure-module, the domain actions
    and the API daemon): keep the returned file open while modifying"""
    fp = open(SETTINGS_LOCK, "a")
    fcntl.flock(fp, fcntl.LOCK_EX)
    return fp


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def write_file(path, content, mode=0o644):
    """Atomic write; returns True if the content changed"""
    if isinstance(content, str):
        content = content.encode()
    try:
        with open(path, "rb") as fp:
            if fp.read() == content:
                if (os.stat(path).st_mode & 0o777) != mode:
                    os.chmod(path, mode)
                return False
    except FileNotFoundError:
        pass
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fp:
        fp.write(content)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return True


def write_secret(name, value):
    """A secret file under state/secrets, 0600, without trailing newline:
    KumoMTA reads the whole file as the key value"""
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    return write_file(os.path.join(SECRETS_DIR, name), value, 0o600)


def read_secret(name, default=""):
    try:
        with open(os.path.join(SECRETS_DIR, name)) as fp:
            return fp.read()
    except FileNotFoundError:
        return default


def remove_secret(name):
    try:
        os.unlink(os.path.join(SECRETS_DIR, name))
        return True
    except FileNotFoundError:
        return False


def genpw(length=32):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def ensure_api_credentials():
    """Credentials of the local HTTP API, used by the module actions"""
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    if not read_secret("api_password"):
        write_secret("api_password", genpw())
    password = read_secret("api_password")
    write_file(API_ENV, f"KUMO_API_USER={API_USER}\nKUMO_API_PASSWORD={password}\n", 0o600)


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt, hashlib.sha256((salt + password).encode()).hexdigest()


def read_smtp_users():
    """{username: {salt, sha256}} from the 0600 secrets file"""
    try:
        with open(os.path.join(SECRETS_DIR, "smtp_users.json")) as fp:
            return json.load(fp)
    except FileNotFoundError:
        return {}


def write_smtp_users(users):
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    changed = write_file(os.path.join(SECRETS_DIR, "smtp_users.json"),
                         json.dumps(users, indent=1, sort_keys=True), 0o600)
    # The TOML copy is the one read by KumoMTA
    toml = {name: {"salt": u["salt"], "sha256": u["sha256"]} for name, u in sorted(users.items())}
    changed |= write_file(os.path.join(SECRETS_DIR, "smtp_users.toml"), toml_dumps({"user": toml}), 0o600)
    return changed


def read_integrations_secrets():
    """{name: {salt, sha256}} of the integration credentials (0600)"""
    try:
        with open(os.path.join(SECRETS_DIR, "integrations.json")) as fp:
            return json.load(fp)
    except FileNotFoundError:
        return {}


def write_integrations(settings, hashes):
    """Write the credentials and their policy for KumoMTA (0600 TOML)"""
    os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)
    changed = write_file(os.path.join(SECRETS_DIR, "integrations.json"),
                         json.dumps(hashes, indent=1, sort_keys=True), 0o600)
    table = {}
    for integ in settings["integrations"]:
        cred = hashes.get(integ["name"])
        if not cred:
            continue
        table[integ["name"]] = {
            "salt": cred["salt"],
            "sha256": cred["sha256"],
            "tenant": integ.get("tenant") or "",
            "tenant_prefix": integ.get("tenant_prefix") or "",
            "scopes": list(integ.get("scopes") or []),
            "max_message_rate": integ.get("max_message_rate") or "",
        }
    changed |= write_file(os.path.join(SECRETS_DIR, "integrations.toml"),
                          toml_dumps({"integration": table}), 0o600)
    return changed


def check_integration_password(name, password):
    """True if name/password is a valid integration credential"""
    cred = read_integrations_secrets().get(name)
    if not cred or not password:
        return False
    _, digest = hash_password(password, cred["salt"])
    return hmac.compare_digest(digest, cred["sha256"])


def read_openbao_env():
    try:
        return agent.read_envfile(OPENBAO_ENV)
    except FileNotFoundError:
        return {}


def write_openbao_env(address, token):
    return write_file(OPENBAO_ENV, f"VAULT_ADDR={address}\nVAULT_TOKEN={token}\n", 0o600)


def write_kumod_env(settings):
    """VAULT_ADDR and VAULT_TOKEN of kumod (0600 EnvironmentFile of
    kumomta.service): those of the effective backend. Return them (for
    the restart stamp)."""
    view = vault_view(settings)
    if view:
        env = {"VAULT_ADDR": view["env"]["VAULT_ADDR"], "VAULT_TOKEN": view["env"]["VAULT_TOKEN"]}
        write_file(KUMOD_OPENBAO_ENV, f"VAULT_ADDR={env['VAULT_ADDR']}\nVAULT_TOKEN={env['VAULT_TOKEN']}\n", 0o600)
        return env
    try:
        os.unlink(KUMOD_OPENBAO_ENV)
    except FileNotFoundError:
        pass
    return {}


def remove_openbao_env():
    try:
        os.unlink(OPENBAO_ENV)
        return True
    except FileNotFoundError:
        return False


# --------------------------------------------------------------------------
# Serializers
# --------------------------------------------------------------------------

def toml_key(key):
    return json.dumps(str(key))


def toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        # JSON string escapes are valid TOML basic string escapes
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items()) + " }"
    raise TypeError(f"unsupported TOML value {value!r}")


def toml_dumps(data, prefix=None, header=""):
    """Minimal TOML writer: nested dicts become tables, everything else
    becomes key = value lines"""
    lines = []
    if header:
        lines += ["# " + line if line else "#" for line in header.splitlines()]
        lines.append("")
    tables = []
    for key, value in data.items():
        if isinstance(value, dict):
            tables.append((key, value))
        else:
            lines.append(f"{toml_key(key)} = {toml_value(value)}")
    for key, value in tables:
        name = (prefix + [toml_key(key)]) if prefix else [toml_key(key)]
        lines.append("")
        lines.append("[" + ".".join(name) + "]")
        sub = toml_dumps(value, name)
        if sub:
            lines.append(sub)
    return "\n".join(lines).strip("\n") + ("\n" if prefix is None else "")


def lua_value(value, indent=0):
    pad = "  " * (indent + 1)
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        out = []
        for ch in value:
            code = ord(ch)
            if ch == "\\":
                out.append("\\\\")
            elif ch == '"':
                out.append('\\"')
            elif code < 32 or code == 127:
                out.append("\\%03d" % code)
            else:
                out.append(ch)
        return '"' + "".join(out) + '"'
    if isinstance(value, (list, tuple)):
        if not value:
            return "{}"
        return "{\n" + "".join(f"{pad}{lua_value(v, indent + 1)},\n" for v in value) + "  " * indent + "}"
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = []
        for key, val in value.items():
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(key)):
                lkey = str(key)
            else:
                lkey = "[" + lua_value(str(key)) + "]"
            items.append(f"{pad}{lkey} = {lua_value(val, indent + 1)},\n")
        return "{\n" + "".join(items) + "  " * indent + "}"
    raise TypeError(f"unsupported Lua value {value!r}")


# --------------------------------------------------------------------------
# Networks, cluster
# --------------------------------------------------------------------------

def normalize_network(value):
    """Return the canonical CIDR string or raise ValueError"""
    value = value.strip()
    return str(ipaddress.ip_network(value, strict=False))


def is_ip_address(value):
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


# Private and local networks: the metrics route without public access
PRIVATE_NETWORKS = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                    "100.64.0.0/10", "::1/128", "fc00::/7"]


def metrics_allowlist(settings):
    """ip_allowlist of the metrics route, empty for no restriction"""
    allow = list(settings["metrics_allowlist"])
    if not settings["metrics_public"]:
        cnet, _ = cluster_info()
        allow = PRIVATE_NETWORKS + ([normalize_network(cnet)] if cnet else []) + allow
    return list(dict.fromkeys(allow))


def cluster_info():
    """(cluster network CIDR, node VPN address) from Redis; None on errors"""
    try:
        rdb = agent.redis_connect(use_replica=True)
        network = rdb.get("cluster/network") or None
        address = rdb.hget(f"node/{os.environ['NODE_ID']}/vpn", "ip_address") or None
        return network, address
    except Exception as ex:
        log(agent.SD_WARNING + f"Cannot read the cluster network: {ex}")
        return None, None


def mail_modules_on_node():
    """{module_id: image_name} of the other NS8 mail modules on this node"""
    node_id = os.environ["NODE_ID"]
    rdb = agent.redis_connect(use_replica=True)
    found = {}
    for module_id, mnode in (rdb.hgetall("cluster/module_node") or {}).items():
        if str(mnode) != str(node_id) or module_id == os.environ.get("MODULE_ID"):
            continue
        image_url = rdb.hget(f"module/{module_id}/environment", "IMAGE_URL") or ""
        image_name = image_url.rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0]
        if image_name in MAIL_MODULE_PORTS or image_name == "kumomta":
            found[module_id] = image_name
    return found


def listener_ports(settings):
    ports = []
    if settings["inbound_enabled"]:
        ports.append(int(settings["inbound_port"]))
    if settings["submission_enabled"]:
        ports.append(int(settings["submission_port"]))
    return ports


def tcp_port_in_use(port):
    """True if a socket listens on the TCP port, on IPv4 or IPv6.

    Like agent.tcp_port_in_use, but with SO_REUSEADDR: connections that
    the server closed leave the port in TIME_WAIT for about a minute, and
    a plain bind() then fails although nothing listens. kumod binds with
    SO_REUSEADDR too, so such a port is free for it. A node without IPv6
    is checked on IPv4 only."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue  # address family not available on this node
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((address, port))
        except OSError as ex:
            if ex.errno == errno.EADDRINUSE:
                return True
            if ex.errno != errno.EADDRNOTAVAIL:
                raise
        finally:
            sock.close()
    return False


def offers_cluster_relay(settings):
    """NS8 core configures a smarthost "app" with port 25 and no
    authentication: kumomta can be offered only with its port-25 listener"""
    return bool(settings["cluster_relay"] and settings["inbound_enabled"]
                and int(settings["inbound_port"]) == 25)


# --------------------------------------------------------------------------
# DKIM
# --------------------------------------------------------------------------

def dkim_paths(domain, selector):
    base = os.path.join(DKIM_DIR, domain)
    return os.path.join(base, f"{selector}.key"), os.path.join(base, f"{selector}.pub")


def generate_dkim_key():
    """(private PEM, public DER base64) of a new RSA 2048 key"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return pem, public_from_private(pem)


def public_from_private(pem):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("DKIM signing requires an RSA private key")
    der = key.public_key().public_bytes(serialization.Encoding.DER,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


def store_dkim_public(domain, selector, public_b64):
    _, pubfile = dkim_paths(domain, selector)
    os.makedirs(os.path.dirname(pubfile), mode=0o755, exist_ok=True)
    write_file(pubfile, public_b64 + "\n", 0o644)


def store_dkim_private(domain, selector, pem):
    keyfile, _ = dkim_paths(domain, selector)
    os.makedirs(os.path.dirname(keyfile), mode=0o755, exist_ok=True)
    write_file(keyfile, pem, 0o600)


def dkim_record(domain, selector):
    """The DNS TXT record to publish, or None without a public key"""
    _, pubfile = dkim_paths(domain, selector)
    try:
        with open(pubfile) as fp:
            public = fp.read().strip()
    except FileNotFoundError:
        return None
    return {
        "name": f"{selector}._domainkey.{domain}",
        "type": "TXT",
        "value": f"v=DKIM1; k=rsa; p={public}",
    }


def cluster_group(settings):
    """OpenBao group of the peers sharing a throttle store: lowercase
    letters, digits and dashes, ending with a letter (ns8-openbao group ID
    format). "" when standalone."""
    identity = store_identity(settings)
    if not identity:
        return ""
    slug = re.sub(r"[^a-z0-9]+", "-", identity.lower()).strip("-")
    return f"kumomta-{slug}"[:57].rstrip("-") + "-peers"


def vault_view(settings):
    """The effective OpenBao backend, or None (local secrets).

    Precedence: the provisioned token (vault_auth "provisioned" and a token
    issued by ns8-openbao), then the pasted token, then local. The
    provisioned backend uses ns8-kv/modules/<module id>; with an approved
    cluster group, "shared" is ns8-kv/groups/<group> and its token."""
    if not settings["vault_enabled"]:
        return None
    if settings.get("vault_auth") == "provisioned":
        state = openbao_client.load_state()
        token = openbao_client.read_token()
        if state.get("address") and token:
            view = {"source": "provisioned",
                    "env": {"VAULT_ADDR": state["address"], "VAULT_TOKEN": token},
                    "mount": state.get("kv_mount") or openbao_client.KV_MOUNT,
                    "path": state["kv_prefix"], "key": "", "shared": None}
            group = cluster_group(settings) and openbao_client.granted_group(cluster_group(settings))
            if group:
                view["shared"] = {"source": "group", "group_id": group["group_id"],
                                  "env": {"VAULT_ADDR": state["address"],
                                          "VAULT_TOKEN": openbao_client.read_group_token(group["group_id"])},
                                  "mount": view["mount"], "path": group["kv_prefix"], "key": ""}
            return view
    env = read_openbao_env()
    if env.get("VAULT_ADDR") and env.get("VAULT_TOKEN"):
        return {"source": "token", "env": env, "mount": settings["vault_mount"],
                "path": settings["vault_path"], "key": settings["vault_key"], "shared": None}
    return None


def vault_on(settings):
    """True when the secrets of KumoMTA are read from OpenBao"""
    return vault_view(settings) is not None


def shared_target(settings):
    """Where the secrets shared by cluster peers live: the approved group,
    the pasted-token path (shared by the instances using the same path), or
    None (provisioned without a group: peer-to-peer sharing only)"""
    view = vault_view(settings)
    if not view:
        return None
    if view["shared"]:
        return view["shared"]
    return view if view["source"] == "token" else None


def openbao_secret_path(settings, *parts, target=None):
    target = target or vault_view(settings)
    base = (target["path"] if target else settings["vault_path"]).strip("/")
    return "/".join([p for p in [base] + list(parts) if p])


def dkim_vault_path(settings, domain, selector, target=None):
    return openbao_secret_path(settings, "dkim", domain, selector, target=target)


class OpenBaoHTTPError(RuntimeError):
    def __init__(self, status, path):
        super().__init__(f"OpenBao answered {status} for {path}")
        self.status = status


def _target(settings, env, target):
    if target is None:
        target = vault_view(settings) or {"env": {}, "mount": settings["vault_mount"],
                                         "key": settings["vault_key"], "source": "token"}
    if env is not None:
        target = dict(target, env=env)
    address = target["env"].get("VAULT_ADDR", "").rstrip("/")
    token = target["env"].get("VAULT_TOKEN", "")
    if not address or not token:
        raise RuntimeError("OpenBao address or token not set")
    return target, address, token


def _http_error(target, code, path):
    if code == 403 and target.get("source") in ("provisioned", "group"):
        openbao_client.mark_reprovision()  # the timer provisions again
    return OpenBaoHTTPError(code, path)


def openbao_write(settings, path, value, env=None, *, create_only=False, target=None):
    """Write a KV v2 secret: {field: value}. Raises RuntimeError"""
    target, address, token = _target(settings, env, target)
    field = target["key"] or "key"
    url = f"{address}/v1/{target['mount'].strip('/')}/data/{path}"
    payload = {"data": {field: value}}
    if create_only:
        payload["options"] = {"cas": 0}
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "X-Vault-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except urllib.error.HTTPError as ex:
        raise _http_error(target, ex.code, path) from None
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise RuntimeError(f"cannot reach OpenBao: {ex}") from None


def openbao_read(settings, path, env=None, target=None):
    """Read the field of a KV v2 secret. Raises RuntimeError"""
    target, address, token = _target(settings, env, target)
    field = target["key"] or "key"
    url = f"{address}/v1/{target['mount'].strip('/')}/data/{path}"
    req = urllib.request.Request(url, method="GET", headers={"X-Vault-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as ex:
        raise _http_error(target, ex.code, path) from None
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise RuntimeError(f"cannot reach OpenBao: {ex}") from None
    value = ((payload.get("data") or {}).get("data") or {}).get(field)
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"no '{field}' field in {path}")
    return value


def view_signature(view):
    """What identifies a backend (no token): migration is needed when it changes"""
    if not view:
        return None
    return (view["env"].get("VAULT_ADDR", "").rstrip("/"), view["mount"].strip("/"), view["path"].strip("/"))


def provisioned_client_step(settings, previous_view=None, run=None):
    """Provisioned mode: get or refresh the token of this module, ask for
    the cluster group, and copy the secrets of the previous backend to the
    new one when it changed. Return (status, warnings); status is the
    result of openbao_client.maintain(). Never raises on OpenBao errors:
    the module keeps working with the pasted token or its local secrets."""
    warnings = []
    wanted = bool(settings["vault_enabled"] and settings.get("vault_auth") == "provisioned"
                  and settings.get("vault_provider"))
    status = openbao_client.maintain(settings.get("vault_provider") or "", False, run=run, wanted=wanted)
    if wanted and status in ("provisioned", "reprovisioned") and cluster_group(settings) \
            and not openbao_client.granted_group(cluster_group(settings)):
        try:
            openbao_client.request_access(settings["vault_provider"], False, [cluster_group(settings)], run=run)
        except openbao_client.ClientError as ex:
            log(agent.SD_WARNING + f"OpenBao group request not recorded: {ex.code}")
    if status == "pending":
        warnings.append({"id": "openbao_client_pending", "items": [settings.get("vault_provider") or ""]})
    elif status == "dropped":
        warnings.append({"id": "openbao_client_dropped", "items": []})
    new_view = vault_view(settings)
    if previous_view and new_view and view_signature(previous_view) != view_signature(new_view):
        copied, failed = migrate_vault_secrets(settings, previous_view, new_view)
        if copied:
            log(f"Secrets copied to the new OpenBao path: {', '.join(copied)}")
        if failed:
            log(agent.SD_WARNING + "Secrets not copied to the new OpenBao path: " + ", ".join(failed))
            warnings.append({"id": "openbao_migration_incomplete", "items": failed})
    return status, warnings


# Secrets of the OpenBao backend, by name under the base path
SECRET_NAMES = {"smarthost": "smarthost_password_set", "webhook": "webhook_token_set",
                "webhook_signing": "webhook_signing_secret_set", "cluster_redis": "cluster_redis_password_set"}


def migrate_vault_secrets(settings, source, destination):
    """Copy the secrets of the module from one OpenBao backend to another,
    e.g. from the pasted-token path to ns8-kv/modules/<id> when switching to
    provisioned mode. Values never leave this process. Return (copied,
    failed) name lists; a secret missing at the source is skipped."""
    copied, failed = [], []
    names = [(n, [n]) for n, marker in SECRET_NAMES.items() if settings.get(marker)]
    names += [(f"{d['selector']}._domainkey.{d['domain']}", ["dkim", d["domain"], d["selector"]])
              for d in settings["domains"]]
    for name, parts in names:
        try:
            value = openbao_read(settings, openbao_secret_path(settings, *parts, target=source), target=source)
        except OpenBaoHTTPError as ex:
            if ex.status == 404:
                continue
            failed.append(name)
            continue
        except RuntimeError as ex:
            if "no '" in str(ex):
                continue
            failed.append(name)
            continue
        try:
            openbao_write(settings, openbao_secret_path(settings, *parts, target=destination), value,
                          target=destination)
            copied.append(name)
        except RuntimeError:
            failed.append(name)
    return copied, failed


def vault_only_items(settings):
    """Secrets that exist only in OpenBao: without OpenBao, KumoMTA cannot
    use them. Names and paths only, never the values."""
    if not vault_on(settings):
        return []
    items = []
    for dom in settings["domains"]:
        keyfile, pubfile = dkim_paths(dom["domain"], dom["selector"])
        if os.path.exists(pubfile) and not os.path.exists(keyfile):
            items.append({
                "kind": "dkim_key",
                "name": f"{dom['selector']}._domainkey.{dom['domain']}",
                "domain": dom["domain"],
                "selector": dom["selector"],
                "path": dkim_vault_path(settings, dom["domain"], dom["selector"]),
            })
    if settings["smarthost_password_set"] and not read_secret("smarthost_password"):
        items.append({"kind": "smarthost_password", "name": "smarthost_password",
                      "path": openbao_secret_path(settings, "smarthost")})
    if settings["webhook_token_set"] and not read_secret("webhook_token"):
        items.append({"kind": "webhook_token", "name": "webhook_token",
                      "path": openbao_secret_path(settings, "webhook")})
    if (settings.get("cluster_redis_password_set") and settings.get("cluster_store") == "manual"
            and not read_secret(CLUSTER_PASSWORD)):
        items.append({"kind": "cluster_redis_password", "name": "cluster_redis_password",
                      "path": openbao_secret_path(settings, "cluster_redis")})
    if settings.get("webhook_signing_secret_set") and not read_secret("webhook_signing_secret"):
        items.append({"kind": "webhook_signing_secret", "name": "webhook_signing_secret",
                      "path": openbao_secret_path(settings, "webhook_signing")})
    return items


def copy_vault_item_to_local(settings, item, env=None):
    """Copy one item of vault_only_items() into its local 0600 file.
    Raises RuntimeError"""
    value = openbao_read(settings, item["path"], env)
    if item["kind"] == "dkim_key":
        try:
            public = public_from_private(value)
        except Exception:
            raise RuntimeError("the OpenBao value is not a PEM private key") from None
        _, pubfile = dkim_paths(item["domain"], item["selector"])
        with open(pubfile) as fp:
            if fp.read().strip() != public:
                raise RuntimeError("the OpenBao key does not match the published DKIM record")
        store_dkim_private(item["domain"], item["selector"], value)
    elif item["kind"] == "smarthost_password":
        write_secret("smarthost_password", value)
    elif item["kind"] in ("webhook_token", "webhook_signing_secret", "cluster_redis_password"):
        write_secret(item["kind"], value)
    else:
        raise RuntimeError(f"unknown item kind {item['kind']}")


# --------------------------------------------------------------------------
# Sending domains: DKIM keys, DNS records, validation
# --------------------------------------------------------------------------

class DomainError(Exception):
    """A domain request the caller can fix: code is the validation code"""

    def __init__(self, code, value=""):
        super().__init__(code)
        self.code = code
        self.value = value


def read_shared_dkim_key(settings, domain, selector, target=None):
    """The private key at the OpenBao path of a domain, or None when there
    is none. Raises RuntimeError when OpenBao cannot answer. target: the
    shared store (shared_target()) or, by default, the module backend."""
    try:
        return openbao_read(settings, dkim_vault_path(settings, domain, selector, target), target=target)
    except OpenBaoHTTPError as ex:
        if ex.status == 404:
            return None
        raise


def _dkim_file(path):
    try:
        with open(path) as fp:
            return fp.read()
    except FileNotFoundError:
        return None


def _dkim_public(pem):
    try:
        return public_from_private(pem)
    except Exception:
        raise DomainError("invalid_private_key") from None


def _create_shared_dkim_key(settings, domain, selector, pem, target=None):
    """Return the key committed at this selector, including on a concurrent create."""
    try:
        openbao_write(settings, dkim_vault_path(settings, domain, selector, target), pem,
                      create_only=True, target=target)
    except OpenBaoHTTPError as ex:
        if ex.status == 400:  # KV v2 reports a CAS mismatch as HTTP 400
            winner = read_shared_dkim_key(settings, domain, selector, target)
            if winner is not None:
                return winner
        raise
    return pem


def install_dkim_key(settings, domain, selector, pem=None, *, source="domain", rotate=False):
    """Install a domain's key under the caller's settings lock. In a cluster a
    selector's fingerprint is immutable. Only explicit generation or shared
    OpenBao provisioning may create a missing key without an import."""
    cluster = clustered(settings)
    if cluster and rotate:
        raise DomainError("cluster_rotation_refused", domain)
    vault = vault_on(settings)
    # Shared store of the peers: the pasted-token path or the approved
    # group; provisioned without a group, keys are shared peer to peer
    shared_store = shared_target(settings) if cluster else None
    keyfile, pubfile = dkim_paths(domain, selector)
    local = _dkim_file(keyfile)
    published = _dkim_file(pubfile) if cluster else None
    supplied_public = _dkim_public(pem) if pem is not None else None
    local_public = _dkim_public(local) if cluster and local is not None else None

    def check_fingerprint(key):
        public = _dkim_public(key)
        if cluster:
            if (published is not None and published.strip() != public) or (local_public and local_public != public):
                raise DomainError("local_key_conflict", domain)
            if supplied_public and supplied_public != public:
                raise DomainError("shared_key_exists", domain)
        return public

    shared = None
    if (cluster and shared_store) or (vault and not cluster and source != "domain"):
        try:
            shared = read_shared_dkim_key(settings, domain, selector, shared_store)
        except RuntimeError as ex:
            log(agent.SD_ERR + str(ex))
            raise DomainError("openbao_read_failed", domain) from None
    if source == "shared" and shared is None:
        raise DomainError("shared_key_missing", domain)
    if source == "shared" or (cluster and shared is not None):
        candidate = shared
    elif source == "generate" and rotate:
        candidate, _ = generate_dkim_key()
    elif pem is not None:
        candidate = pem
    elif local is not None:
        candidate = local
    elif shared is not None:
        candidate = shared
    else:
        if cluster and (published is not None or (not shared_store and source != "generate")):
            raise DomainError("cluster_key_required", domain)
        candidate, _ = generate_dkim_key()

    public = check_fingerprint(candidate)
    if vault:
        if cluster and shared_store and shared is None:
            candidate = _create_shared_dkim_key(settings, domain, selector, candidate, shared_store)
            public = check_fingerprint(candidate)
        if cluster and (shared_store is None or shared_store.get("source") == "group"):
            # kumod reads the module path only: keep a copy of the shared key there
            openbao_write(settings, dkim_vault_path(settings, domain, selector), candidate)
        elif not cluster and (shared is None or _dkim_public(shared) != public):
            openbao_write(settings, dkim_vault_path(settings, domain, selector), candidate)
    else:
        store_dkim_private(domain, selector, candidate)
    store_dkim_public(domain, selector, public)
    if vault and local is not None:
        os.unlink(keyfile)  # Only discard the local copy after both stores succeeded.
    return "openbao" if vault else "local"


def remove_dkim_files(domain, selector):
    keyfile, pubfile = dkim_paths(domain, selector)
    for path in (keyfile, pubfile):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
    try:
        os.rmdir(os.path.dirname(keyfile))
    except OSError:
        pass


def key_location(settings, dom):
    keyfile, pubfile = dkim_paths(dom["domain"], dom["selector"])
    if vault_on(settings):
        if os.path.exists(keyfile):
            return "local_not_in_openbao"
        return "openbao" if os.path.exists(pubfile) else "missing"
    return "local" if os.path.exists(keyfile) else "missing"


def spf_mechanism(settings):
    return settings["spf_include"] or f"a:{settings['hostname']}"


def domain_records(settings, dom):
    """DNS records to publish for a sending domain"""
    domain = dom["domain"]
    records = []
    dkim = dkim_record(domain, dom["selector"])
    if dkim:
        records.append(dict(dkim, check="dkim", required=True,
                            purpose="DKIM public key of the selector"))
    records.append({
        "check": "spf", "required": True, "type": "TXT", "name": domain,
        "value": f"v=spf1 {spf_mechanism(settings)} ~all",
        "purpose": f"SPF: authorize this MTA. Add {spf_mechanism(settings)} to the existing SPF record, if any",
    })
    # Aggregate reports to dmarc_reports_address (ns8-parsedmarc reads them
    # through a "parsedmarc" rule, docs/parsedmarc.md), else to dmarc@domain
    rua = settings.get("dmarc_reports_address") or f"dmarc@{domain}"
    records.append({
        "check": "dmarc", "required": False, "type": "TXT", "name": f"_dmarc.{domain}",
        "value": f"v=DMARC1; p=none; rua=mailto:{rua}",
        "purpose": "DMARC policy (recommended): start with p=none, then quarantine or reject",
    })
    reports_domain = rua.rpartition("@")[2].lower()
    if reports_domain != domain and not domain.endswith("." + reports_domain):
        records.append({
            "check": "dmarc_report_auth", "required": False, "type": "TXT",
            "name": f"{domain}._report._dmarc.{reports_domain}", "value": "v=DMARC1",
            "purpose": f"On {reports_domain}: allows the reports of {domain} to go to {rua}. One wildcard "
                       f"record *._report._dmarc.{reports_domain} covers every domain",
        })
    if settings.get("tls_reports_address"):
        records.append({
            "check": "tls_rpt", "required": False, "type": "TXT", "name": f"_smtp._tls.{domain}",
            "value": f"v=TLSRPTv1; rua=mailto:{settings['tls_reports_address']}",
            "purpose": "SMTP TLS reporting (recommended): receivers report TLS failures of mail to this domain",
        })
    if settings["bounce_domain"]:
        records.append({
            "check": "return_path", "required": False, "type": "CNAME",
            "name": f"{RETURN_PATH_PREFIX}.{domain}", "value": settings["bounce_domain"] + ".",
            "purpose": f"Return path (recommended): envelope senders @{RETURN_PATH_PREFIX}.{domain} "
                       "bring bounces and feedback reports back to this MTA",
        })
    return records


def find_domain(settings, domain):
    domain = domain.lower().rstrip(".")
    return next((d for d in settings["domains"] if d["domain"] == domain), None)


def domain_view(settings, dom):
    """Public view of a sending domain: no secret"""
    return {
        "domain": dom["domain"],
        "selector": dom["selector"],
        "owner": dom.get("owner") or "",
        "tenant": dom.get("tenant") or "",
        "status": dom.get("status") or "pending",
        "last_checked": dom.get("last_checked") or "",
        "checks": dom.get("checks") or [],
        "key_location": key_location(settings, dom),
        "dkim_record": dkim_record(dom["domain"], dom["selector"]),
        "records": domain_records(settings, dom),
    }


def attach_dns_state(views, path="dns-records.json"):
    """Add to the domain views what ns8-dnshelper did with their records
    (bin/publish-dns-records): view["dns"] = {zone, status, detail, records}"""
    try:
        with open(path) as fp:
            published = json.load(fp).get("domains") or {}
    except (OSError, ValueError, AttributeError):
        published = {}
    for view in views:
        if view["domain"] in published:
            view["dns"] = published[view["domain"]]
    return views


def add_domain(settings, domain, selector="", owner="", tenant="", pem=None):
    """Add a sending domain and install its DKIM key. The caller holds
    settings_lock() and saves the settings. Raises DomainError"""
    domain = (domain or "").lower().rstrip(".")
    selector = (selector or "kumo1").lower()
    if not DOMAIN_RE.match(domain) or domain.startswith("*."):
        raise DomainError("invalid_domain", domain)
    if not SELECTOR_RE.match(selector):
        raise DomainError("invalid_selector", selector)
    if not TENANT_RE.match(tenant or ""):
        raise DomainError("invalid_tenant", tenant)
    if find_domain(settings, domain):
        raise DomainError("domain_exists", domain)
    try:
        install_dkim_key(settings, domain, selector, pem)
    except RuntimeError as ex:
        log(agent.SD_ERR + str(ex))
        raise DomainError("openbao_write_failed", domain) from None
    entry = {"domain": domain, "selector": selector, "owner": owner or "",
             "tenant": tenant or "", "status": "pending", "last_checked": "", "checks": []}
    settings["domains"] = sorted(settings["domains"] + [entry], key=lambda d: d["domain"])
    return entry


def remove_domain(settings, domain, owner=None):
    """Remove a sending domain and its local key files. owner restricts the
    removal to the domains of an integration. Raises DomainError"""
    dom = find_domain(settings, domain)
    if not dom or (owner is not None and (dom.get("owner") or "") != owner):
        raise DomainError("domain_not_found", domain)
    settings["domains"] = [d for d in settings["domains"] if d["domain"] != dom["domain"]]
    remove_dkim_files(dom["domain"], dom["selector"])
    return dom


# --------------------------------------------------------------------------
# Inbound address rules, forwarding destinations, SRS
# (docs/inbound-routing.md)
# --------------------------------------------------------------------------

RULE_MATCHES = ["exact", "prefix", "suffix", "catch_all"]
RULE_ACTIONS = ["forward", "relay", "reject", "drop", "store", "webhook", "parsedmarc"]
# Actions that keep the message in the inbound store (kumomta-api)
STORING_ACTIONS = ["store", "webhook", "parsedmarc"]
DESTINATION_STATUSES = ["pending", "verified"]
MAX_RULE_DESTINATIONS = 10      # forwarding destinations of one rule
MAX_RULE_MESSAGES = 1000000     # largest max_messages
GENERATED_LENGTH = 6            # random characters of a generated local part
GENERATED_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"   # no 0/o, 1/l
INTERNAL_TOKEN = "internal_token"   # kumod -> kumomta-api, secrets/, 0600
WEBHOOK_SECRET_PREFIX = "inbound_webhook_"
DESTINATION_TOKEN_TTL = 24 * 3600
SRS_KEY = "srs_key"             # under state/secrets, 0600
SRS_MAX_AGE_DAYS = 21           # how long a rewritten sender accepts bounces
SRS_HASH_LENGTH = 6             # base32 characters of the HMAC
SRS_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
# Local parts of RFC 5321 dot-atoms (no quoted strings), lowercased
LOCAL_PART_RE = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class InboundError(Exception):
    """An inbound rule or destination request the caller can fix"""

    def __init__(self, code, field, value=""):
        super().__init__(code)
        self.code = code
        self.field = field
        self.value = value


def parse_utc(value):
    """Epoch seconds of an ISO 8601 date-time ("2026-12-31T23:59:59Z"), or
    None for an empty value. Raises ValueError"""
    if not value:
        return None
    parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return int(parsed.timestamp())


def find_rule(settings, rule_id):
    return next((r for r in settings["inbound_rules"] if r["id"] == rule_id), None)


def find_destination(settings, dest_id):
    return next((d for d in settings["forward_destinations"] if d["id"] == dest_id), None)


def inbound_rule_domains(settings):
    return sorted({r["domain"] for r in settings["inbound_rules"]})


def find_webhook(settings, webhook_id):
    return next((w for w in settings["inbound_webhooks"] if w["id"] == webhook_id), None)


def reserved_inbound_domains(settings):
    """Domains a rule cannot use: the SRS, reply and bounce domains"""
    reserved = set()
    for key in ("srs_domain", "reply_domain", "bounce_domain"):
        if settings.get(key):
            reserved.add(settings[key])
    if settings.get("bounce_domain"):
        reserved |= {f"{RETURN_PATH_PREFIX}.{d['domain']}" for d in settings["domains"]}
    return reserved


def normalize_rule(settings, data, current=None):
    """Validated rule from the request data, merged over the current rule
    when updating. Raises InboundError"""
    rule = dict(RULE_DEFAULTS)
    rule.update(current or {})
    for key in RULE_FIELDS:
        if key in data:
            rule[key] = data[key]
    rule["domain"] = str(rule["domain"] or "").lower().rstrip(".")
    rule["local_part"] = str(rule["local_part"] or "").lower()
    rule["label"] = str(rule["label"] or "")
    rule["tenant"] = str(rule["tenant"] or "")
    rule["owner"] = str(rule["owner"] or "")
    rule["expires_at"] = str(rule["expires_at"] or "")
    rule["enabled"] = bool(rule["enabled"])
    rule["destinations"] = list(dict.fromkeys(str(d) for d in (rule["destinations"] or [])))
    rule["webhook_id"] = str(rule["webhook_id"] or "")
    rule["reply_through"] = bool(rule["reply_through"])
    try:
        rule["max_messages"] = int(rule["max_messages"] or 0)
    except (TypeError, ValueError):
        raise InboundError("invalid_max_messages", "max_messages", str(rule["max_messages"])) from None
    if not 0 <= rule["max_messages"] <= MAX_RULE_MESSAGES:
        raise InboundError("invalid_max_messages", "max_messages", str(rule["max_messages"]))

    if not DOMAIN_RE.match(rule["domain"]) or rule["domain"].startswith("*."):
        raise InboundError("invalid_domain", "domain", rule["domain"])
    if rule["domain"] in reserved_inbound_domains(settings):
        raise InboundError("reserved_domain", "domain", rule["domain"])
    if rule["match"] not in RULE_MATCHES:
        raise InboundError("invalid_match", "match", rule["match"])
    if rule["match"] == "catch_all":
        rule["local_part"] = ""
    elif not LOCAL_PART_RE.match(rule["local_part"]):
        raise InboundError("invalid_local_part", "local_part", rule["local_part"])
    if rule["action"] not in RULE_ACTIONS:
        raise InboundError("invalid_action", "action", rule["action"])
    if len(rule["label"]) > 128:
        raise InboundError("invalid_label", "label", rule["label"])
    if not TENANT_RE.match(rule["tenant"]):
        raise InboundError("invalid_tenant", "tenant", rule["tenant"])
    if rule["owner"] and rule["owner"] not in [i["name"] for i in settings["integrations"]]:
        raise InboundError("integration_not_found", "owner", rule["owner"])
    try:
        parse_utc(rule["expires_at"])
    except ValueError:
        raise InboundError("invalid_expires_at", "expires_at", rule["expires_at"]) from None

    if rule["action"] == "forward":
        if not settings.get("srs_domain"):
            raise InboundError("srs_domain_required", "action", rule["action"])
        if not rule["destinations"] or len(rule["destinations"]) > MAX_RULE_DESTINATIONS:
            raise InboundError("invalid_destinations", "destinations", ",".join(rule["destinations"]))
        for dest_id in rule["destinations"]:
            dest = find_destination(settings, dest_id)
            if not dest or (dest.get("owner") or "") != rule["owner"]:
                raise InboundError("destination_not_found", "destinations", dest_id)
        if rule["reply_through"]:
            if not settings.get("reply_domain"):
                raise InboundError("reply_domain_required", "reply_through", "true")
            if not find_domain(settings, rule["domain"]):
                # The replies leave from the masked address: its domain signs them
                raise InboundError("alias_domain_not_sending", "reply_through", rule["domain"])
    else:
        rule["destinations"] = []
        rule["reply_through"] = False
    if rule["action"] == "webhook":
        hook = find_webhook(settings, rule["webhook_id"])
        if not hook or (hook.get("owner") or "") != rule["owner"]:
            raise InboundError("webhook_not_found", "webhook_id", rule["webhook_id"])
    else:
        rule["webhook_id"] = ""
    if rule["action"] == "parsedmarc":
        if not settings.get("parsedmarc_module"):
            raise InboundError("parsedmarc_module_required", "action", rule["action"])
        if rule["owner"]:
            raise InboundError("invalid_action", "action", rule["action"])
    if rule["action"] == "relay" and rule["domain"] not in [r["domain"] for r in settings["inbound_routes"]]:
        raise InboundError("inbound_route_required", "action", rule["domain"])

    for other in settings["inbound_rules"]:
        if other["id"] != rule["id"] and (other["domain"], other["match"], other["local_part"]) == \
                (rule["domain"], rule["match"], rule["local_part"]):
            raise InboundError("rule_exists", "local_part", rule["local_part"])
    return rule


RULE_FIELDS = ("domain", "match", "local_part", "action", "destinations", "enabled", "expires_at",
               "label", "owner", "tenant", "webhook_id", "max_messages", "reply_through")
RULE_DEFAULTS = {"id": "", "domain": "", "match": "exact", "local_part": "", "action": "forward",
                 "destinations": [], "enabled": True, "expires_at": "", "label": "", "owner": "",
                 "tenant": "", "created": "", "webhook_id": "", "max_messages": 0,
                 "reply_through": False, "limit_reached": False}


def generated_local_part(settings, domain, prefix=""):
    """A random local part not used by another exact rule of the domain:
    <prefix>.<random> or <random>"""
    prefix = str(prefix or "").lower().strip(".")
    taken = {r["local_part"] for r in settings["inbound_rules"] if r["domain"] == domain and r["match"] == "exact"}
    for _ in range(50):
        token = "".join(secrets.choice(GENERATED_ALPHABET) for _ in range(GENERATED_LENGTH))
        candidate = f"{prefix}.{token}" if prefix else token
        if candidate not in taken:
            return candidate
    raise InboundError("rule_exists", "local_part", prefix)


def add_rule(settings, data):
    """Add an inbound rule. With "generate", the local part is random
    (local_part is then an optional prefix). The caller holds
    settings_lock() and saves the settings. Raises InboundError"""
    data = dict(data)
    if data.pop("generate", False):
        if data.get("match", "exact") != "exact":
            raise InboundError("invalid_match", "match", str(data.get("match")))
        prefix = str(data.get("local_part") or "")
        if prefix and not LOCAL_PART_RE.match(prefix.lower()):
            raise InboundError("invalid_local_part", "local_part", prefix)
        domain = str(data.get("domain") or "").lower().rstrip(".")
        data["local_part"] = generated_local_part(settings, domain, prefix)
    rule = normalize_rule(settings, data)
    rule["id"] = "r" + secrets.token_hex(6)
    rule["created"] = utcnow()
    settings["inbound_rules"] = settings["inbound_rules"] + [rule]
    return rule


def update_rule(settings, rule_id, data, owner=None):
    current = find_rule(settings, rule_id)
    if not current or (owner is not None and (current.get("owner") or "") != owner):
        raise InboundError("rule_not_found", "id", rule_id)
    data = {k: v for k, v in data.items() if k not in ("owner", "generate")}   # ownership never moves
    rule = normalize_rule(settings, data, current)
    if data.get("enabled") or "max_messages" in data:
        # Enabled again, or a new limit: count from the stored counter again
        rule["limit_reached"] = False
    settings["inbound_rules"] = [rule if r["id"] == rule_id else r for r in settings["inbound_rules"]]
    return rule


def remove_rule(settings, rule_id, owner=None):
    rule = find_rule(settings, rule_id)
    if not rule or (owner is not None and (rule.get("owner") or "") != owner):
        raise InboundError("rule_not_found", "id", rule_id)
    settings["inbound_rules"] = [r for r in settings["inbound_rules"] if r["id"] != rule_id]
    return rule


def rule_address(rule):
    if rule["match"] == "exact":
        return f"{rule['local_part']}@{rule['domain']}"
    if rule["match"] == "prefix":
        return f"{rule['local_part']}*@{rule['domain']}"
    if rule["match"] == "suffix":
        return f"*{rule['local_part']}@{rule['domain']}"
    return f"*@{rule['domain']}"


def rule_state(settings, rule, now=None):
    """active, disabled, expired or unverified (a forward rule whose
    destinations are not verified yet)"""
    now = time.time() if now is None else now
    if not rule.get("enabled", True):
        return "disabled"
    if rule.get("limit_reached"):
        return "limit_reached"
    expires = parse_utc(rule.get("expires_at") or "")
    if expires is not None and expires <= now:
        return "expired"
    if rule["action"] == "forward":
        dests = [find_destination(settings, d) for d in rule["destinations"]]
        if not any(d and d.get("status") == "verified" for d in dests):
            return "unverified"
    return "active"


def rule_view(settings, rule, counters=None):
    """Public view of a rule: the destinations with their address and
    status, the message counter of the inbound store (counters: {rule id:
    (count, last time)})"""
    view = {k: rule.get(k, RULE_DEFAULTS.get(k)) for k in (
        "id", "domain", "match", "local_part", "action", "enabled", "expires_at", "label", "owner",
        "tenant", "created", "webhook_id", "max_messages", "reply_through")}
    count, last = (counters or {}).get(rule["id"], (0, ""))
    view["message_count"] = int(count)
    view["last_message_at"] = last or ""
    view["address"] = rule_address(rule)
    view["state"] = rule_state(settings, rule)
    view["destinations"] = []
    for dest_id in rule.get("destinations") or []:
        dest = find_destination(settings, dest_id)
        view["destinations"].append({"id": dest_id, "address": dest["address"] if dest else "",
                                     "status": dest["status"] if dest else "missing"})
    return view


def destination_view(settings, dest):
    """Public view of a destination: never the token hash"""
    view = {k: dest.get(k) or "" for k in ("id", "address", "status", "owner", "created", "verified_at")}
    view["rules"] = [r["id"] for r in settings["inbound_rules"] if dest["id"] in (r.get("destinations") or [])]
    return view


def add_destination(settings, address, owner=""):
    """Add a pending destination. Returns (destination, token): the token
    goes in the confirmation link and is stored only as a hash. The caller
    holds settings_lock() and saves the settings. Raises InboundError"""
    address = str(address or "").strip()
    local, _, domain = address.rpartition("@")
    address = f"{local}@{domain.lower()}"
    if not EMAIL_RE.match(address):
        raise InboundError("invalid_address", "address", address)
    if domain.lower() in inbound_rule_domains(settings) or domain.lower() in reserved_inbound_domains(settings):
        # Forwarding to an address this MTA handles itself would loop
        raise InboundError("local_destination", "address", address)
    if owner and owner not in [i["name"] for i in settings["integrations"]]:
        raise InboundError("integration_not_found", "owner", owner)
    if any(d["address"].lower() == address.lower() and (d.get("owner") or "") == owner
           for d in settings["forward_destinations"]):
        raise InboundError("destination_exists", "address", address)
    dest = {"id": "d" + secrets.token_hex(6), "address": address, "status": "pending", "owner": owner,
            "created": utcnow(), "verified_at": ""}
    token = issue_destination_token(dest)
    settings["forward_destinations"] = settings["forward_destinations"] + [dest]
    return dest, token


def issue_destination_token(dest):
    token = secrets.token_urlsafe(32)
    dest["token_sha256"] = hashlib.sha256(token.encode()).hexdigest()
    dest["token_expires"] = int(time.time()) + DESTINATION_TOKEN_TTL
    return token


def confirm_destination(settings, dest_id=None, token=None, owner=None):
    """Mark a destination verified, by id (administrator) or by the token of
    its confirmation link. Raises InboundError"""
    if token is not None:
        digest = hashlib.sha256(str(token).encode()).hexdigest()
        dest = next((d for d in settings["forward_destinations"]
                     if d.get("token_sha256") and hmac.compare_digest(d["token_sha256"], digest)), None)
        if not dest or int(dest.get("token_expires") or 0) < time.time():
            raise InboundError("invalid_token", "token")
    else:
        dest = find_destination(settings, dest_id)
        if not dest or (owner is not None and (dest.get("owner") or "") != owner):
            raise InboundError("destination_not_found", "id", dest_id or "")
    dest["status"] = "verified"
    dest["verified_at"] = dest.get("verified_at") or utcnow()
    dest.pop("token_sha256", None)
    dest.pop("token_expires", None)
    return dest


def remove_destination(settings, dest_id, owner=None):
    dest = find_destination(settings, dest_id)
    if not dest or (owner is not None and (dest.get("owner") or "") != owner):
        raise InboundError("destination_not_found", "id", dest_id)
    users = [r["id"] for r in settings["inbound_rules"] if dest_id in (r.get("destinations") or [])]
    if users:
        raise InboundError("destination_in_use", "id", ",".join(users))
    settings["forward_destinations"] = [d for d in settings["forward_destinations"] if d["id"] != dest_id]
    return dest


def webhook_secret_name(webhook_id):
    return WEBHOOK_SECRET_PREFIX + webhook_id


def webhook_view(settings, hook, last=None):
    """Public view of an inbound webhook endpoint: never its secret.
    last: {webhook id: (status, time)} of the latest deliveries"""
    view = {k: hook.get(k, "") for k in ("id", "url", "owner", "description", "created")}
    view["enabled"] = bool(hook.get("enabled", True))
    view["rules"] = [r["id"] for r in settings["inbound_rules"] if r.get("webhook_id") == hook["id"]]
    status, when = (last or {}).get(hook["id"], ("", ""))
    view["last_status"] = status or ""
    view["last_delivery_at"] = when or ""
    return view


def check_webhook_url(url):
    url = str(url or "").strip()
    if not re.match(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[^\s]*)?$", url) or len(url) > 2048:
        raise InboundError("invalid_url", "url", url)
    return url


def add_webhook(settings, url, owner="", description=""):
    """Add an inbound webhook endpoint. Returns (webhook, secret): the
    secret is shown once and kept in a 0600 file. The caller holds
    settings_lock() and saves the settings. Raises InboundError"""
    url = check_webhook_url(url)
    if owner and owner not in [i["name"] for i in settings["integrations"]]:
        raise InboundError("integration_not_found", "owner", owner)
    description = str(description or "")
    if len(description) > 256:
        raise InboundError("invalid_description", "description", description[:32])
    hook = {"id": "w" + secrets.token_hex(6), "url": url, "owner": owner or "",
            "description": description, "enabled": True, "created": utcnow()}
    secret = "whsec_" + secrets.token_urlsafe(32)
    write_secret(webhook_secret_name(hook["id"]), secret)
    settings["inbound_webhooks"] = settings["inbound_webhooks"] + [hook]
    return hook, secret


def update_webhook(settings, webhook_id, data, owner=None):
    """Change url, description, enabled; rotate_secret returns a new
    secret. Returns (webhook, secret or None). Raises InboundError"""
    hook = find_webhook(settings, webhook_id)
    if not hook or (owner is not None and (hook.get("owner") or "") != owner):
        raise InboundError("webhook_not_found", "id", webhook_id)
    if "url" in data:
        hook["url"] = check_webhook_url(data["url"])
    if "description" in data:
        description = str(data["description"] or "")
        if len(description) > 256:
            raise InboundError("invalid_description", "description", description[:32])
        hook["description"] = description
    if "enabled" in data:
        hook["enabled"] = bool(data["enabled"])
    secret = None
    if data.get("rotate_secret"):
        secret = "whsec_" + secrets.token_urlsafe(32)
        write_secret(webhook_secret_name(hook["id"]), secret)
    return hook, secret


def remove_webhook(settings, webhook_id, owner=None):
    hook = find_webhook(settings, webhook_id)
    if not hook or (owner is not None and (hook.get("owner") or "") != owner):
        raise InboundError("webhook_not_found", "id", webhook_id)
    users = [r["id"] for r in settings["inbound_rules"] if r.get("webhook_id") == webhook_id]
    if users:
        raise InboundError("webhook_in_use", "id", ",".join(users))
    settings["inbound_webhooks"] = [w for w in settings["inbound_webhooks"] if w["id"] != webhook_id]
    remove_secret(webhook_secret_name(webhook_id))
    return hook


def ensure_internal_token():
    """Secret of the internal endpoints of kumomta-api (kumod -> daemon,
    on the loopback), generated once"""
    token = read_secret(INTERNAL_TOKEN)
    if not token:
        token = genpw(48)
        write_secret(INTERNAL_TOKEN, token)
    return token


def internal_url(path=""):
    """Base URL of the internal endpoints of kumomta-api"""
    port = daemon_port()
    return f"http://127.0.0.1:{port}/internal{path}" if port else ""


def alias_disable_token(rule_id):
    """Token of the disable link of a masked address: the rule id and an
    HMAC of it (key: the internal token), so the link needs no storage"""
    mac = hmac.new(ensure_internal_token().encode(), ("disable:" + rule_id).encode(), hashlib.sha256).digest()
    return f"{rule_id}.{base64.b32encode(mac).decode()[:24].lower()}"


def check_alias_disable_token(token):
    """Rule id of a valid disable token, or None"""
    rule_id, _, _ = str(token or "").partition(".")
    if not re.match(r"^r[0-9a-f]{12}$", rule_id):
        return None
    return rule_id if hmac.compare_digest(alias_disable_token(rule_id), str(token)) else None


def alias_disable_url(settings, rule_id):
    if not settings.get("api_host"):
        return ""
    return f"https://{settings['api_host']}/api/v1/alias/{alias_disable_token(rule_id)}"


def reverse_entry(settings, entry):
    """Reverse alias as the policy sees it: masked address, contact, the
    verified destinations of the rule, enabled while the rule is active"""
    rule = find_rule(settings, entry["rule_id"])
    destinations = []
    if rule:
        destinations = [d["address"] for d in (find_destination(settings, i) for i in rule["destinations"])
                        if d and d.get("status") == "verified"]
    enabled = bool(rule and rule.get("reply_through") and rule_state(settings, rule) == "active"
                   and settings.get("reply_domain"))
    return {"token": entry["token"], "rule_id": entry["rule_id"], "alias": entry["alias"],
            "contact": entry["contact"], "destinations": destinations, "enabled": enabled}


def disable_rule(settings, rule_id, limit_reached=False):
    """Disable a rule (disable link) or mark its limit reached. Returns the
    rule or None. The caller holds settings_lock() and saves"""
    rule = find_rule(settings, rule_id)
    if not rule:
        return None
    if limit_reached:
        rule["limit_reached"] = True
    else:
        rule["enabled"] = False
    return rule


def confirmation_url(settings, token):
    """Link of the confirmation message, on the HTTPS API host name; empty
    without api_host (the administrator confirms the destination)"""
    if not settings.get("api_host"):
        return ""
    return f"https://{settings['api_host']}/api/v1/confirm-destination/{token}"


def confirmation_message(settings, dest, url):
    """Content of the confirmation message, for the KumoMTA injection API"""
    sender = f"postmaster@{settings['srs_domain'] or settings['hostname']}"
    text = (
        f"Hello,\n\n"
        f"Mail sent to addresses of {settings['hostname']} is about to be forwarded to\n"
        f"{dest['address']}.\n\n"
        f"If you expect this, confirm the address by opening this link within 24 hours:\n\n"
        f"{url}\n\n"
        f"If you did not ask for it, ignore this message: nothing will be forwarded\n"
        f"to you.\n"
    )
    return {
        "envelope_sender": sender,
        "content": {
            "from": {"email": sender, "name": "Mail forwarding"},
            "subject": "Confirm the forwarding of mail to this address",
            "text_body": text,
            "headers": {"Auto-Submitted": "auto-generated"},
        },
        "recipients": [{"email": dest["address"]}],
    }


def send_confirmation(settings, dest, token):
    """Send the confirmation message through kumod. Returns True if sent,
    False without api_host (no link to send)"""
    url = confirmation_url(settings, token)
    if not url:
        return False
    api_request("/api/inject/v1", method="POST", body=confirmation_message(settings, dest, url))
    return True


def ensure_srs_key():
    """The SRS secret (0600), generated once; returned"""
    key = read_secret(SRS_KEY)
    if not key:
        key = genpw(48)
        write_secret(SRS_KEY, key)
    return key


def srs_day(now=None):
    return int((time.time() if now is None else now) // 86400) % 1024


def srs_timestamp(day):
    return SRS_ALPHABET[(day // 32) % 32] + SRS_ALPHABET[day % 32]


def srs_hash(key, timestamp, domain, local):
    """First SRS_HASH_LENGTH base32 characters of HMAC-SHA256 over the
    lowercased timestamp, domain and local part. The policy computes the
    same value with kumo.digest.hmac_sha256."""
    data = (timestamp + domain + local).lower().encode()
    mac = hmac.new(key.encode(), data, hashlib.sha256).digest()
    return base64.b32encode(mac).decode()[:SRS_HASH_LENGTH]


def srs_encode(key, address, srs_domain, now=None):
    """SRS0=<hash>=<timestamp>=<domain>=<local>@<srs_domain>"""
    local, _, domain = address.rpartition("@")
    timestamp = srs_timestamp(srs_day(now))
    return f"SRS0={srs_hash(key, timestamp, domain, local)}={timestamp}={domain}={local}@{srs_domain}"


def srs_decode(key, local_part, now=None):
    """Original address of an SRS0 local part, or None if it is not one of
    ours, its hash is wrong or it is older than SRS_MAX_AGE_DAYS"""
    parts = local_part.split("=", 4)
    if len(parts) != 5 or parts[0].upper() != "SRS0":
        return None
    _, mac, timestamp, domain, local = parts
    timestamp = timestamp.upper()
    if len(timestamp) != 2 or any(c not in SRS_ALPHABET for c in timestamp):
        return None
    if not hmac.compare_digest(mac.upper(), srs_hash(key, timestamp, domain, local)):
        return None
    day = SRS_ALPHABET.index(timestamp[0]) * 32 + SRS_ALPHABET.index(timestamp[1])
    if (srs_day(now) - day) % 1024 > SRS_MAX_AGE_DAYS:
        return None
    return f"{local}@{domain}"


def inbound_policy_data(settings, now=None):
    """Content of inbound_rules.toml: the active rules by domain and match
    type, with their forwarding addresses. Disabled and expired rules, and
    rules that reached max_messages, are left out, so their addresses answer 550; an expiry still in the future
    is checked by the policy, which compares it with the current time.
    Forward rules without a verified destination are rendered as
    "unverified": the policy answers 450, so senders retry while the
    destination is confirmed."""
    now = time.time() if now is None else now
    domains = {}
    by_id = {}
    for rule in settings["inbound_rules"]:
        # The domain stays listed even when all its rules are inactive:
        # the policy still owns it and answers 550 instead of relaying
        dom = domains.setdefault(rule["domain"], {"exact": {}, "prefix": [], "suffix": []})
        state = rule_state(settings, rule, now)
        if state in ("disabled", "limit_reached", "expired"):
            continue
        entry = {"id": rule["id"], "action": rule["action"], "tenant": rule.get("tenant") or "",
                 "address": rule_address(rule)}
        if rule.get("max_messages"):
            entry["max_messages"] = int(rule["max_messages"])
        if rule["action"] == "forward":
            if state == "unverified":
                entry["action"] = "unverified"
            entry["to"] = [d["address"] for d in (find_destination(settings, i) for i in rule["destinations"])
                           if d and d.get("status") == "verified"]
            if rule.get("reply_through") and settings.get("reply_domain"):
                entry["reply_through"] = True
        expires = parse_utc(rule.get("expires_at") or "")
        if expires is not None:
            entry["expires"] = expires
        by_id[rule["id"]] = entry
        if rule["match"] == "exact":
            dom["exact"][rule["local_part"]] = entry
        elif rule["match"] == "catch_all":
            dom["catch_all"] = entry
        else:
            dom[rule["match"]].append(dict(entry, value=rule["local_part"]))
    for dom in domains.values():
        # Longest prefix or suffix first
        for key in ("prefix", "suffix"):
            dom[key].sort(key=lambda e: -len(e["value"]))
    data = {
        "srs_domain": settings.get("srs_domain") or "",
        "max_received": int(settings.get("forward_max_received") or 25),
        "domain": domains,
        # Forwarded copies (smtp_server_data fan-out) find their rule here
        "rule": by_id,
        "reply_domain": settings.get("reply_domain") or "",
        "spam_check": bool(settings.get("inbound_spam_check") and settings.get("rspamd_url")),
        "managed_scan": settings.get("scanner_mode", "disabled") != "disabled",
        # Internal endpoints of kumomta-api: inbound store, counters,
        # reverse aliases; the token is KEYS.internal_token
        "internal_url": internal_url(),
    }
    arc_domain = settings.get("forward_arc_domain") or ""
    dom = find_domain(settings, arc_domain) if arc_domain else None
    if dom:
        arc = {"domain": dom["domain"], "selector": dom["selector"]}
        view = vault_view(settings)
        if view:
            arc["vault_mount"] = view["mount"]
            arc["vault_path"] = dkim_vault_path(settings, dom["domain"], dom["selector"], target=view)
            if view["key"]:
                arc["vault_key"] = view["key"]
        else:
            arc["filename"] = f"{C_DKIM}/{dom['domain']}/{dom['selector']}.key"
        data["arc"] = arc
    return data


def dns_txt(name, timeout=5.0):
    """(list of TXT strings, error): error is None, "nxdomain" or a message"""
    import dns.exception
    import dns.resolver
    resolver = dns.resolver.Resolver()
    resolver.lifetime = timeout
    resolver.timeout = timeout
    try:
        answer = resolver.resolve(name, "TXT")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return [], "nxdomain"
    except (dns.exception.DNSException, OSError) as ex:
        return [], ex.__class__.__name__
    return [b"".join(r.strings).decode(errors="replace") for r in answer], None


def dns_cname(name, timeout=5.0):
    import dns.exception
    import dns.resolver
    resolver = dns.resolver.Resolver()
    resolver.lifetime = timeout
    resolver.timeout = timeout
    try:
        answer = resolver.resolve(name, "CNAME")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return [], "nxdomain"
    except (dns.exception.DNSException, OSError) as ex:
        return [], ex.__class__.__name__
    return [str(r.target).rstrip(".").lower() for r in answer], None


def dkim_p(value):
    """The p= tag of a DKIM TXT record, without blanks"""
    for tag in value.split(";"):
        key, _, val = tag.strip().partition("=")
        if key.strip() == "p":
            return re.sub(r"\s+", "", val)
    return None


def _check(name, required, status, detail):
    return {"name": name, "required": required, "status": status, "detail": detail}


def validate_domain(settings, dom, resolver_txt=dns_txt, resolver_cname=dns_cname):
    """Check the DNS of a sending domain and update dom in place: status
    (pending, verified, failed), last_checked and checks. A missing record
    is pending, a published but different record is failed."""
    checks = []
    domain = dom["domain"]
    _, pubfile = dkim_paths(domain, dom["selector"])
    try:
        with open(pubfile) as fp:
            public = fp.read().strip()
    except FileNotFoundError:
        public = None
    name = f"{dom['selector']}._domainkey.{domain}"
    values, err = resolver_txt(name)
    dkim_values = [v for v in values if "p=" in v]
    if public is None:
        checks.append(_check("dkim", True, "fail", "no DKIM key: generate it"))
    elif err:
        checks.append(_check("dkim", True, "missing", f"{name}: no TXT record ({err})"))
    elif any(dkim_p(v) == public for v in dkim_values):
        checks.append(_check("dkim", True, "pass", f"{name} matches the key"))
    elif dkim_values:
        checks.append(_check("dkim", True, "fail", f"{name} publishes another key"))
    else:
        checks.append(_check("dkim", True, "missing", f"{name}: no DKIM TXT record"))

    mechanism = spf_mechanism(settings).lower()
    values, err = resolver_txt(domain)
    spf = [v for v in values if v.lower().startswith("v=spf1")]
    if err or not spf:
        checks.append(_check("spf", True, "missing", f"{domain}: no SPF record" + (f" ({err})" if err else "")))
    elif len(spf) > 1:
        checks.append(_check("spf", True, "fail", f"{domain}: more than one SPF record"))
    elif mechanism in spf[0].lower().split():
        checks.append(_check("spf", True, "pass", f"SPF authorizes {mechanism}"))
    else:
        checks.append(_check("spf", True, "fail", f"SPF does not include {mechanism}"))

    values, err = resolver_txt(f"_dmarc.{domain}")
    dmarc = [v for v in values if v.lower().startswith("v=dmarc1")]
    if dmarc:
        checks.append(_check("dmarc", False, "pass", "DMARC record found"))
    else:
        checks.append(_check("dmarc", False, "missing", f"_dmarc.{domain}: no DMARC record (recommended)"))
    if settings.get("tls_reports_address"):
        values, err = resolver_txt(f"_smtp._tls.{domain}")
        if [v for v in values if v.lower().startswith("v=tlsrptv1")]:
            checks.append(_check("tls_rpt", False, "pass", "TLS-RPT record found"))
        else:
            checks.append(_check("tls_rpt", False, "missing", f"_smtp._tls.{domain}: no TLS-RPT record (recommended)"))

    if settings["bounce_domain"]:
        name = f"{RETURN_PATH_PREFIX}.{domain}"
        targets, err = resolver_cname(name)
        if settings["bounce_domain"].lower() in targets:
            checks.append(_check("return_path", False, "pass", f"{name} points to {settings['bounce_domain']}"))
        elif targets:
            checks.append(_check("return_path", False, "fail", f"{name} points elsewhere"))
        else:
            checks.append(_check("return_path", False, "missing", f"{name}: no CNAME (recommended)"))

    required = [c for c in checks if c["required"]]
    if all(c["status"] == "pass" for c in required):
        status = "verified"
    elif any(c["status"] == "fail" for c in required):
        status = "failed"
    else:
        status = "pending"
    dom.update({"status": status, "last_checked": utcnow(), "checks": checks})
    return dom


def validate_domains(names=None, owner=None):
    """Validate the given domains (all if names is None; only those of
    owner if set) without holding the lock during the DNS queries, then
    store the results and apply the policy. Return the domain views."""
    settings = load_settings()
    targets = [copy.deepcopy(d) for d in settings["domains"]
               if (names is None or d["domain"] in names)
               and (owner is None or (d.get("owner") or "") == owner)]
    results = {d["domain"]: validate_domain(settings, d) for d in targets}
    with settings_lock():
        settings = load_settings()
        for dom in settings["domains"]:
            res = results.get(dom["domain"])
            if res and res["selector"] == dom["selector"]:
                for key in ("status", "last_checked", "checks"):
                    dom[key] = res[key]
        save_settings(settings)
        apply_policy()
    return [domain_view(settings, d) for d in settings["domains"] if d["domain"] in results]


# --------------------------------------------------------------------------
# Multi-node cluster (docs/cluster.md). Every instance is a peer: no
# coordinator. A shared throttle store (an ns8-valkey instance or any
# Redis/Valkey) makes throttles and connection limits global; each peer
# can run tsa-daemon, and every kumod publishes its log records to the
# daemons of the peers that use the same store.
# --------------------------------------------------------------------------

CLUSTER_STORES = ["none", "valkey", "manual"]
CLUSTER_SERVICE = "kumomta-cluster"       # module/<id>/srv/tcp/kumomta-cluster
CLUSTER_EVENT = "kumomta-cluster-changed"
CLUSTER_FAILURES_BEFORE_LOCAL = 2         # failed checks before local throttles
# ns8-valkey integration: service records and the guarded action that
# creates the client credentials (role valkeyclient, authorization
# valkey@any:valkeyclient in build-images.sh)
VALKEY_SERVICE = "valkey"
VALKEY_GRANT_ACTION = "grant-client"     # every call rotates the password
VALKEY_REVOKE_ACTION = "revoke-client"

CLUSTER_REASONS = {
    "store_not_found": "the Valkey instance {store} does not exist or publishes no endpoint",
    "credentials_unavailable": "no credentials for the throttle store {store}",
    "store_unreachable": "the throttle store {store} does not answer",
    "no_cluster_address": "this node has no cluster VPN address",
}


def clustered(settings):
    return settings.get("cluster_store", "none") != "none"


def tsa_port():
    """TCP port of tsa-daemon: the third TCP port of the module, or the
    port allocated later by an install made with an image that asked for
    two ports only. None when missing."""
    ports = [p for p in os.environ.get("TCP_PORTS", "").split(",") if p]
    if len(ports) >= 3:
        return int(ports[2])
    if os.environ.get("KUMO_TSA_PORT"):
        return int(os.environ["KUMO_TSA_PORT"])
    return None


def ensure_tsa_port():
    """Allocate the TSA port of an upgraded install, once. The caller dumps
    the environment (agent.dump_env)."""
    port = tsa_port()
    if port:
        return port
    start, _end = agent.allocate_ports(1, "tcp", keep_existing=True)
    agent.set_env("KUMO_TSA_PORT", str(start))
    os.environ["KUMO_TSA_PORT"] = str(start)
    return start


def kumomta_modules():
    """{module_id: node_id} of the kumomta instances of the cluster"""
    rdb = agent.redis_connect(use_replica=True)
    found = {}
    for module_id, node_id in (rdb.hgetall("cluster/module_node") or {}).items():
        image_url = rdb.hget(f"module/{module_id}/environment", "IMAGE_URL") or ""
        image_name = image_url.rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0]
        if image_name == "kumomta":
            found[module_id] = str(node_id)
    return found


def service_records(service):
    """{module_id: record} of the providers of a tcp service (no secrets)"""
    rdb = agent.redis_connect(use_replica=True)
    return {rec["module_id"]: rec for rec in agent.list_service_providers(rdb, service, "tcp")}


def _read_json(path):
    try:
        with open(path) as fp:
            return json.load(fp)
    except (FileNotFoundError, ValueError):
        return {}


def read_cluster_state():
    return _read_json(CLUSTER_STATE)


def write_cluster_state(state):
    os.makedirs(CLUSTER_DIR, mode=0o700, exist_ok=True)
    return write_file(CLUSTER_STATE, json.dumps(state, indent=1, sort_keys=True) + "\n", 0o644)


def read_store_info():
    return _read_json(CLUSTER_STORE)


def write_store_info(info):
    os.makedirs(CLUSTER_DIR, mode=0o700, exist_ok=True)
    return write_file(CLUSTER_STORE, json.dumps(info, indent=1, sort_keys=True) + "\n", 0o644)


def bump_store_generation():
    """A new password was stored: kumod read the old one in its init event
    and must restart (the generation is part of the restart stamp; it is a
    random tag, not derived from the password)"""
    info = read_store_info()
    info["generation"] = secrets.token_hex(8)
    write_store_info(info)


def forget_store_credentials():
    """Drop the password and the user name of the throttle store"""
    changed = remove_secret(CLUSTER_PASSWORD)
    try:
        os.unlink(CLUSTER_STORE)
        changed = True
    except FileNotFoundError:
        pass
    return changed


def _truthy(value):
    return str(value).lower() in ("1", "true", "yes", "on")


def _node_url(host, port, tls=False):
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{'rediss' if tls else 'redis'}://{host}:{int(port)}/"


def store_identity(settings):
    """Peers with the same identity share the throttles, and publish to
    each other's tsa-daemon"""
    if settings["cluster_store"] == "valkey":
        return "valkey:" + settings["cluster_valkey"]
    if settings["cluster_store"] == "manual":
        nodes = sorted(u.rstrip("/").lower() for u in settings["cluster_redis_nodes"])
        return "manual:" + hashlib.sha256(json.dumps(nodes).encode()).hexdigest()[:16]
    return ""


def store_password(settings):
    """Password of the store: a local 0600 file, or OpenBao for a manual
    store while OpenBao is on. "" when unknown."""
    if settings["cluster_store"] == "manual" and vault_on(settings) and not read_secret(CLUSTER_PASSWORD):
        try:
            target = shared_target(settings)
            if target and target.get("source") == "group":
                try:
                    return openbao_read(settings, openbao_secret_path(settings, "cluster_redis", target=target),
                                        target=target)
                except OpenBaoHTTPError as ex:
                    if ex.status != 404:
                        raise
            return openbao_read(settings, openbao_secret_path(settings, "cluster_redis"))
        except RuntimeError as ex:
            log(agent.SD_WARNING + f"Cannot read the throttle store password from OpenBao: {ex}")
            return ""
    return read_secret(CLUSTER_PASSWORD)


def grant_valkey_client(valkey_id):
    """Ask the ns8-valkey instance for client credentials (guarded action,
    role valkeyclient). The password goes to a 0600 file; the task output
    is never logged. Raises RuntimeError."""
    import agent.tasks
    ret = agent.tasks.run(agent_id=f"module/{valkey_id}", action=VALKEY_GRANT_ACTION, data={},
                          extra={"isNotificationHidden": True})
    if ret.get("exit_code") != 0:
        raise RuntimeError(f"{VALKEY_GRANT_ACTION} of {valkey_id} failed (exit code {ret.get('exit_code')})")
    output = ret.get("output") or {}
    if not isinstance(output, dict) or not output.get("password"):
        raise RuntimeError(f"{VALKEY_GRANT_ACTION} of {valkey_id} returned no password")
    write_secret(CLUSTER_PASSWORD, output["password"])
    write_store_info({
        "valkey": valkey_id,
        "cluster_id": output.get("cluster_id") or "",
        # seeds and mode as granted, merged with those of the record
        "seeds": [f"{n['host']}:{int(n['port'])}" for n in (output.get("nodes") or [])
                  if isinstance(n, dict) and n.get("host") and n.get("port")],
        "cluster": bool(output.get("cluster")) or output.get("ha_mode") == "cluster",
        "granted_to": os.environ.get("MODULE_ID", ""),
        "username": output.get("username") or "",
        "generation": secrets.token_hex(8),
    })


def revoke_valkey_client(valkey_id):
    """Best effort: drop the Valkey user of this instance (ns8-valkey also
    drops it on module-removed)"""
    import agent.tasks
    try:
        ret = agent.tasks.run(agent_id=f"module/{valkey_id}", action=VALKEY_REVOKE_ACTION, data={},
                              extra={"isNotificationHidden": True})
        if ret.get("exit_code") != 0:
            log(agent.SD_WARNING + f"{VALKEY_REVOKE_ACTION} of {valkey_id} failed (exit code {ret.get('exit_code')})")
    except Exception as ex:
        log(agent.SD_WARNING + f"{VALKEY_REVOKE_ACTION} of {valkey_id} failed: {ex}")


def resolve_store(settings, fetch):
    """({nodes, username, cluster, label}, reason): where the throttle
    store is and how to log in, no secrets. nodes are redis:// URLs."""
    if settings["cluster_store"] == "valkey":
        valkey_id = settings["cluster_valkey"]
        info = read_store_info()
        try:
            records = service_records(VALKEY_SERVICE)
        except Exception as ex:
            log(agent.SD_WARNING + f"Cannot read the Valkey service records: {ex}")
            records = {}
        rec = records.get(valkey_id)
        if not rec and info.get("valkey") == valkey_id and info.get("cluster_id"):
            # The configured member was removed: another member of the same
            # Valkey cluster serves the same data with the same credentials
            rec = next((r for _mid, r in sorted(records.items())
                        if r.get("cluster_id") == info["cluster_id"] and r.get("host") and r.get("port")), None)
        if not rec or not rec.get("host") or not rec.get("port"):
            return None, "store_not_found"
        if fetch and (not read_secret(CLUSTER_PASSWORD) or info.get("valkey") != valkey_id
                      or info.get("granted_to") != os.environ.get("MODULE_ID", "")):
            try:
                grant_valkey_client(valkey_id)
            except Exception as ex:
                log(agent.SD_WARNING + f"Cannot get the Valkey credentials of {valkey_id}: {ex}")
            info = read_store_info()
        if not read_secret(CLUSTER_PASSWORD) or info.get("valkey") != valkey_id:
            return None, "credentials_unavailable"
        # Seeds: the record endpoint, its nodes list, and the nodes of the
        # grant-client output. ha_mode "cluster" (or cluster true) selects
        # the Valkey Cluster protocol, also with a single seed.
        tls = _truthy(rec.get("tls", ""))
        nodes = [_node_url(rec["host"], rec["port"], tls)]
        seeds = (rec.get("nodes") or "").split(",") + list(info.get("seeds") or [])
        for extra in seeds:
            host, _, port = extra.strip().rpartition(":")
            if host and port.isdigit() and _node_url(host.strip("[]"), port, tls) not in nodes:
                nodes.append(_node_url(host.strip("[]"), port, tls))
        is_cluster = (rec.get("ha_mode") == "cluster" or _truthy(rec.get("cluster", ""))
                      or bool(info.get("cluster")) or len(nodes) > 1)
        return {"nodes": nodes, "username": info.get("username") or "",
                "cluster": is_cluster,
                "label": valkey_id if rec.get("module_id") == valkey_id
                else f"{valkey_id} (via {rec.get('module_id')})"}, ""
    nodes = list(settings["cluster_redis_nodes"])
    if not store_password(settings) and settings["cluster_redis_password_set"]:
        return None, "credentials_unavailable"
    return {"nodes": nodes, "username": settings["cluster_redis_username"],
            "cluster": bool(settings["cluster_redis_cluster"]) or len(nodes) > 1,
            "label": ", ".join(nodes)}, ""


def store_ping(store, password, timeout=3.0):
    """(True, "") when a node of the store answers PING with these
    credentials. The error never contains the password."""
    import redis
    err = "no node"
    for url in store["nodes"]:
        try:
            conn = redis.Redis.from_url(url, username=store.get("username") or None,
                                        password=password or None, socket_timeout=timeout,
                                        socket_connect_timeout=timeout)
            try:
                if conn.ping():
                    return True, ""
            finally:
                conn.close()
        except Exception as ex:
            err = ex.__class__.__name__
    return False, err


def tsa_reachable(urls, timeout=2.0):
    """Number of tsa-daemon URLs that accept a TCP connection"""
    import socket
    count = 0
    for url in urls:
        host, _, port = url.split("//", 1)[-1].rpartition(":")
        try:
            with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
                count += 1
        except (OSError, ValueError):
            pass
    return count


def designated_tsa_hosts(identity):
    """{module_id: url} of the designated TSA hosts of a store (records)"""
    hosts = {}
    for module_id, rec in service_records(CLUSTER_SERVICE).items():
        if rec.get("store") == identity and _truthy(rec.get("tsa", "")) and rec.get("host") and rec.get("port"):
            hosts[module_id] = f"http://{rec['host']}:{int(rec['port'])}"
    return hosts


def tsa_peers(settings, identity):
    """TSA URLs of the other peers with the same store"""
    urls = []
    try:
        records = service_records(CLUSTER_SERVICE)
    except Exception as ex:
        log(agent.SD_WARNING + f"Cannot read the cluster records: {ex}")
        return urls
    for module_id, rec in sorted(records.items()):
        if module_id == os.environ.get("MODULE_ID") or rec.get("store") != identity:
            continue
        if _truthy(rec.get("tsa", "")) and rec.get("host") and rec.get("port"):
            urls.append(f"http://{rec['host']}:{int(rec['port'])}")
    return urls


def _cluster_local(state, previous, reason, immediate):
    """Local throttles, unless the store failed only once since it last
    answered: a short restart of the store does not restart every peer
    (hysteresis of CLUSTER_FAILURES_BEFORE_LOCAL checks)"""
    failures = int(previous.get("failures") or 0) + 1
    if (not immediate and previous.get("mode") == "shared" and previous.get("store") == state["store"]
            and failures < CLUSTER_FAILURES_BEFORE_LOCAL):
        kept = dict(previous)
        kept.update({"failures": failures, "tsa_listen": state["tsa_listen"],
                     "tsa_publish": state["tsa_publish"], "tsa_subscribe": state["tsa_subscribe"],
                     "tsa_reachable": state.get("tsa_reachable", 0)})
        return kept
    state.update({"mode": "local", "reason": reason, "redis": None, "failures": failures})
    return state


def evaluate_cluster(settings, fetch=True, immediate=False):
    """Decide how kumod uses the cluster and return the new state (no
    secrets): mode (standalone, shared, local), reason, store, redis
    {nodes, username, cluster}, tsa_listen, tsa_publish, tsa_subscribe.
    Network checks only: the caller writes the state and renders.

    fetch: ask ns8-valkey for credentials when needed (not in
    ExecStartPre). immediate: no hysteresis (startup, explicit changes)."""
    previous = read_cluster_state()
    port = tsa_port()
    state = {"mode": "standalone", "reason": "", "store": "", "store_label": "", "redis": None,
             "tsa_listen": "", "tsa_publish": [], "tsa_subscribe": [], "failures": 0}
    if not clustered(settings):
        if settings["tsa_enabled"] and port:
            url = f"http://127.0.0.1:{port}"
            state.update({"tsa_listen": f"127.0.0.1:{port}", "tsa_publish": [url], "tsa_subscribe": [url]})
        return state

    identity = store_identity(settings)
    state["store"] = identity
    _, address = cluster_info()
    own = ""
    if settings["tsa_enabled"] and port and address:
        own = f"http://{address}:{port}"
        state["tsa_listen"] = f"{address}:{port}"
    # kumod publishes to the designated TSA hosts only, and subscribes to
    # its own daemon (or to one of them): peers without TSA joining or
    # leaving leave these lists, and kumod, untouched
    peers = tsa_peers(settings, identity)
    state["tsa_publish"] = ([own] if own else []) + peers
    state["tsa_subscribe"] = [own] if own else peers[:1]
    state["tsa_reachable"] = tsa_reachable(state["tsa_publish"]) if peers else int(bool(own))
    if not address and settings["cluster_store"] == "valkey":
        # ns8-valkey is reached through the cluster VPN
        return _cluster_local(state, previous, "no_cluster_address", True)

    store, reason = resolve_store(settings, fetch)
    state["store_label"] = store["label"] if store else settings["cluster_valkey"]
    if not store:
        return _cluster_local(state, previous, reason, True)
    ok, err = store_ping(store, store_password(settings))
    if not ok and fetch and "Authentication" in err and settings["cluster_store"] == "valkey":
        # ns8-valkey rotated or revoked the credentials: ask again, once
        try:
            grant_valkey_client(settings["cluster_valkey"])
            store, reason = resolve_store(settings, False)
            if store:
                ok, err = store_ping(store, store_password(settings))
        except Exception as ex:
            log(agent.SD_WARNING + f"Cannot renew the Valkey credentials: {ex}")
    if not ok or not store:
        log(agent.SD_WARNING + f"Throttle store {state['store_label']} unreachable: {err}")
        return _cluster_local(state, previous, "store_unreachable", immediate)
    state.update({"mode": "shared", "redis": {k: store[k] for k in ("nodes", "username", "cluster")}})
    return state


def cluster_warnings(settings, state=None):
    """Warning shown on every page while a clustered instance uses local
    throttles"""
    state = read_cluster_state() if state is None else state
    if not clustered(settings):
        return []
    warnings = []
    if state.get("tsa_publish") and not state.get("tsa_reachable", 1):
        warnings.append({"id": "tsa_unreachable", "reason": "tsa_unreachable",
                         "message": "No designated TSA host answers: traffic shaping automation is paused "
                                    "(shaping limits still apply)"})
    if state.get("mode") != "local":
        return warnings
    reason = state.get("reason") or "store_unreachable"
    store = state.get("store_label") or settings.get("cluster_valkey") or "?"
    detail = CLUSTER_REASONS.get(reason, reason).format(store=store)
    return [{"id": "cluster_degraded", "reason": reason,
             "message": f"Cluster degraded: {detail}. Throttles and connection limits are local "
                        "to this instance until the store answers again; mail is still sent"}] + warnings


def cluster_record(settings, state):
    """Service record of this peer (no secrets), or None when standalone"""
    if not clustered(settings):
        return None
    _, address = cluster_info()
    port = tsa_port()
    return {
        "host": address or "",
        "port": str(port) if (settings["tsa_enabled"] and port) else "",
        "tsa": "1" if (settings["tsa_enabled"] and port) else "0",
        "store": store_identity(settings),
        "store_type": settings["cluster_store"],
        "node": os.environ.get("NODE_ID", ""),
        "module_uuid": os.environ.get("MODULE_UUID", ""),
        "hostname": settings["hostname"],
        "mode": state.get("mode") or "",
    }


def publish_cluster_record(settings, state, force_event=False):
    """Write module/<id>/srv/tcp/kumomta-cluster. The kumomta-cluster-changed
    event tells the peers to refresh their tsa-daemon list; a change of the
    mode alone fires no event."""
    agent_id = os.environ["AGENT_ID"]
    key = f"{agent_id}/srv/tcp/{CLUSTER_SERVICE}"
    rec = cluster_record(settings, state)
    with agent.redis_connect(privileged=True) as prdb:
        old = prdb.hgetall(key) or {}
        changed = (old != (rec or {}))
        strip = lambda r: {k: v for k, v in (r or {}).items() if k != "mode"}
        notify = force_event or strip(old) != strip(rec)
        trx = prdb.pipeline()
        if changed:
            trx.delete(key)
            if rec:
                trx.hset(key, mapping=rec)
        if notify:
            trx.publish(f"{agent_id}/event/{CLUSTER_EVENT}", json.dumps({
                "module_id": os.environ["MODULE_ID"],
                "module_uuid": os.environ.get("MODULE_UUID", ""),
                "node_id": int(os.environ["NODE_ID"]),
                "store": (rec or {}).get("store", ""),
            }))
        trx.execute()
    return changed


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], stdout=sys.stderr).returncode


def _unit_in_use(unit):
    return systemctl("-q", "is-enabled", unit) == 0 or systemctl("-q", "is-active", unit) == 0


def apply_cluster_services(settings, state):
    """Enable, start or stop tsa-daemon and the health check timer"""
    if state.get("tsa_listen"):
        systemctl("enable", "kumomta-tsa.service")
        if tsa_restart_required() or systemctl("-q", "is-active", "kumomta-tsa.service") != 0:
            if systemctl("restart", "kumomta-tsa.service") == 0:
                stamp_tsa()
    elif _unit_in_use("kumomta-tsa.service"):
        systemctl("disable", "--now", "kumomta-tsa.service")
    if clustered(settings):
        systemctl("enable", "--now", "kumomta-cluster-check.timer")
    elif _unit_in_use("kumomta-cluster-check.timer"):
        systemctl("disable", "--now", "kumomta-cluster-check.timer")
    # Renewal and provisioning of the OpenBao client token (provisioned mode)
    if settings["vault_enabled"] and settings.get("vault_auth") == "provisioned":
        systemctl("enable", "--now", "kumomta-openbao-client.timer")
    elif _unit_in_use("kumomta-openbao-client.timer"):
        systemctl("disable", "--now", "kumomta-openbao-client.timer")


def _file_digest(path):
    try:
        with open(path, "rb") as fp:
            return hashlib.sha256(fp.read()).hexdigest()
    except FileNotFoundError:
        return ""


def tsa_restart_required():
    """tsa-daemon reads its listener only at startup"""
    try:
        with open(TSA_STAMP) as fp:
            stamp = fp.read().strip()
    except FileNotFoundError:
        stamp = None
    return stamp != _file_digest(os.path.join(CONFIG_DIR, "tsa_init.lua"))


def stamp_tsa():
    write_file(TSA_STAMP, _file_digest(os.path.join(CONFIG_DIR, "tsa_init.lua")) + "\n", 0o600)


def cluster_check(prestart=False, immediate=False):
    """Health check of a clustered peer (timer, events, ExecStartPre):
    evaluate the cluster, render the policy and restart kumod when the
    throttle store or the tsa-daemon list changes; KumoMTA reads both in
    its init event only. Returns the new state.

    In ExecStartPre (prestart) nothing is fetched or restarted: kumod
    starts with the policy rendered here. KumoMTA pings the store in its
    init event and does not start if it does not answer, so the startup
    decision is immediate."""
    settings = load_settings()
    if not clustered(settings) or not settings["hostname"]:
        return read_cluster_state()
    previous = read_cluster_state()
    # Network checks (and the credentials request) without the lock: the
    # domain API daemon must not wait for them
    state = evaluate_cluster(settings, fetch=not prestart, immediate=(prestart or immediate))
    with settings_lock():
        current = load_settings()
        if store_identity(current) != store_identity(settings) \
                or current["tsa_enabled"] != settings["tsa_enabled"]:
            return read_cluster_state()  # configure-module changed it meanwhile
        if not prestart and read_cluster_state() != previous:
            # Another check (the ExecStartPre of a restart, an event) wrote
            # the state during our network checks: its decision is newer.
            # Overwriting it could put back a store kumod cannot reach.
            return read_cluster_state()
        write_cluster_state(state)
        changed, restart = write_config(current)
    if prestart:
        return state
    if previous.get("mode") != state.get("mode"):
        if state.get("mode") == "local":
            log(agent.SD_WARNING + cluster_warnings(settings, state)[0]["message"])
        else:
            log(f"Cluster: {state.get('mode')} throttles with {state.get('store_label')}")
    try:
        publish_cluster_record(settings, state)
    except Exception as ex:
        log(agent.SD_WARNING + f"Cannot publish the cluster record: {ex}")
    # tsa-daemon reads its trusted peers at startup only
    if state.get("tsa_listen") and tsa_restart_required() \
            and systemctl("-q", "is-active", "kumomta-tsa.service") == 0:
        if systemctl("restart", "kumomta-tsa.service") == 0:
            stamp_tsa()
    if systemctl("-q", "is-active", "kumomta.service") == 0:
        if restart:
            systemctl("restart", "kumomta.service")
        elif changed:
            try:
                api_request("/api/admin/bump-config-epoch", method="POST")
            except Exception as ex:
                log(agent.SD_WARNING + f"Configuration epoch bump failed: {ex}")
    return state


# --------------------------------------------------------------------------
# Sending IPs and their limits (docs/sending-ips.md). Native KumoMTA
# mechanisms only: one egress source per IP in the default pool; overall
# per-IP limits are named additional_message_rate_throttles and
# additional_connection_limits added in get_egress_path_config; per-IP
# per-provider limits are provider/domain source blocks of shaping.toml with
# the same named limits. Named limits live in the shared store when
# clustered, so they hold per IP across the nodes.
# --------------------------------------------------------------------------

def source_name(settings, address):
    """Egress source of a sending IP. The default route keeps the name
    "default" on a standalone instance (unchanged queues); in a cluster it
    is named after the node, so that its limits are per IP, not global."""
    if address:
        return "ip-" + re.sub(r"[^0-9A-Za-z]", "-", address)
    if clustered(settings):
        return f"node-{os.environ.get('NODE_ID', '0')}"
    return "default"


def limit_specs(entry, key):
    """({limit name: throttle spec}, {limit name: connections}) of a limits
    entry, the names starting with key"""
    rates, conns = {}, {}
    for field, period in PERIODS.items():
        if int(entry.get(field) or 0) > 0:
            rates[f"{key}-{period}"] = f"{int(entry[field])}/{period}"
    if int(entry.get("max_connections") or 0) > 0:
        conns[f"{key}-conn"] = int(entry["max_connections"])
    return rates, conns


def provider_block_name(rule):
    """The provider block of KumoMTA (a preset), or ns8-mx-<suffix> and
    ns8-domain-<domain> for the custom ones"""
    if rule["provider"] in PROVIDER_PRESETS:
        return rule["provider"]
    slug = re.sub(r"[^0-9a-z]", "-", rule["match"].lower().strip("."))
    return f"ns8-{rule['provider']}-{slug}"


def sending_ip_files(settings):
    """(sources, ip_limits, provider blocks, domain blocks) for the policy"""
    ips = settings["sending_ips"] or [{"address": ""}]
    sources, pool, overall, providers, domains = {}, {}, {}, {}, {}
    for ip in ips:
        name = source_name(settings, ip.get("address") or "")
        src = {"ehlo_domain": ip.get("ehlo_domain") or settings["hostname"]}
        if ip.get("address"):
            src["source_address"] = ip["address"]
        sources[name] = src
        pool[name] = {"weight": int(ip.get("weight") or 1)}
        rates, conns = limit_specs(ip, f"ns8-{name}")
        if rates or conns:
            overall[name] = {"rates": rates, "connections": conns}
        for rule in ip.get("providers") or []:
            rates, conns = limit_specs(rule, f"ns8-{name}-{provider_block_name(rule)}")
            block = {}
            if rates:
                block["additional_message_rate_throttles"] = rates
            if conns:
                block["additional_connection_limits"] = conns
            if not block:
                continue
            if rule["provider"] == "domain":
                # a destination domain: its own (domain, source) block
                domains.setdefault(rule["match"].lower(), {"sources": {}})["sources"][name] = block
                continue
            pname = provider_block_name(rule)
            prov = providers.setdefault(pname, {"sources": {}})
            if rule["provider"] == "mx":
                prov["match"] = [{"MXSuffix": "." + rule["match"].lower().lstrip(".")}]
            prov["sources"][name] = block
    return sources, pool, overall, providers, domains


# --------------------------------------------------------------------------
# Rendering of the KumoMTA policy
# --------------------------------------------------------------------------

def keysource(settings, name, local_file):
    """A KumoMTA KeySource: a vault block when OpenBao is enabled, else a
    file under the secrets directory"""
    view = vault_view(settings)
    if view:
        block = {
            "vault_mount": view["mount"],
            "vault_path": openbao_secret_path(settings, name, target=view),
        }
        if view["key"]:
            block["vault_key"] = view["key"]
        return block
    return f"{C_SECRETS}/{local_file}"


def init_settings(settings):
    """Settings KumoMTA reads only in its init event."""
    listeners = []
    if settings["inbound_enabled"]:
        listeners.append({"name": "inbound", "listen": f"0.0.0.0:{settings['inbound_port']}"})
    if settings["submission_enabled"]:
        listeners.append({"name": "submission", "listen": f"0.0.0.0:{settings['submission_port']}"})
    init = {
        "hostname": settings["hostname"],
        "http_listen": f"127.0.0.1:{os.environ.get('TCP_PORT', '8000')}",
        "listeners": listeners,
        "max_message_size": int(settings["max_message_size"]) * 1024 * 1024,
        "tls_certificate": f"{C_TLS}/cert.pem",
        "tls_private_key": f"{C_TLS}/key.pem",
        "webhook": bool(settings["webhook_enabled"] and settings["webhook_url"]),
        "webhook_record_types": list(settings["webhook_record_types"]),
    }
    # Cluster: shared throttle store and tsa-daemon endpoints, as decided by
    # the last cluster evaluation (configure-module, health check). KumoMTA
    # reads both in its init event only. Absent for a standalone instance
    # without TSA: its policy does not change.
    # Log hooks of the event streaming (configured in pre_init): absent
    # while it is off, so that the policy does not change
    sinks = kumomta_events.init_flags(settings)
    if any(sinks.values()):
        init["events"] = sinks
    cluster = read_cluster_state()
    if cluster.get("mode") == "shared" and cluster.get("redis"):
        store = cluster["redis"]
        nodes = list(store["nodes"])
        init["redis"] = {"node": nodes[0] if len(nodes) == 1 else nodes,
                         "cluster": bool(store.get("cluster"))}
        if store.get("username"):
            init["redis"]["username"] = store["username"]
    if cluster.get("tsa_publish"):
        init["tsa"] = {"publish": list(cluster["tsa_publish"]),
                       "subscribe": list(cluster.get("tsa_subscribe") or [])}
    return init


def store_peer_addresses(identity):
    """VPN addresses of the kumomta peers that use the throttle store
    identity, this instance included. A record counts only when its module
    is a kumomta instance and its host is the VPN address of the node that
    runs it, so another module cannot add an address. Raises on errors."""
    rdb = agent.redis_connect(use_replica=True)
    modules = kumomta_modules()
    addresses = set()
    for module_id, rec in service_records(CLUSTER_SERVICE).items():
        node = modules.get(module_id)
        if not node or rec.get("store") != identity:
            continue
        address = rdb.hget(f"node/{node}/vpn", "ip_address") or ""
        if address and address == rec.get("host") and is_ip_address(address):
            addresses.add(address)
    return sorted(addresses)


def render_tsa_init(settings, template_dir):
    """Policy of tsa-daemon, or None when this instance runs none. kumod
    sends no credentials to tsa-daemon: the trust is the source address.
    A clustered daemon trusts the loopback, this node and the VPN
    addresses of the peers using the same throttle store, not the whole
    cluster network. tsa-daemon reads the list at startup only: the
    cluster check restarts it when a peer joins or leaves. If the peers
    cannot be read, it falls back to the cluster network, so the shaping
    feed keeps working."""
    state = read_cluster_state()
    if not state.get("tsa_listen"):
        return None
    trusted = ["127.0.0.1", "::1"]
    if clustered(settings):
        cnet, address = cluster_info()
        if address:
            trusted.append(address)
        try:
            trusted += store_peer_addresses(store_identity(settings))
        except Exception as ex:
            log(agent.SD_WARNING + f"Cannot read the cluster peers, tsa-daemon trusts the cluster network: {ex}")
            if cnet:
                trusted.append(normalize_network(cnet))
    trusted = list(dict.fromkeys(trusted))
    with open(os.path.join(template_dir, "tsa_init.lua")) as fp:
        template = fp.read()
    generated = f"local TSA = {lua_value({'listen': state['tsa_listen'], 'trusted_hosts': trusted})}\n"
    return template.replace("--@@GENERATED@@", generated)


def render(settings, template_path=None):
    """Return {filename: content} of the policy directory"""
    template_path = template_path or os.path.join(os.environ["AGENT_INSTALL_DIR"], "templates", "init.lua")
    with open(template_path) as fp:
        template = fp.read()

    init = init_settings(settings)
    keys = {
        "api_password": f"{C_SECRETS}/api_password",
        "metrics_password": f"{C_SECRETS}/metrics_password",
        "smarthost_password": keysource(settings, "smarthost", "smarthost_password"),
        "webhook_token": keysource(settings, "webhook", "webhook_token"),
        "webhook_signing_secret": keysource(settings, "webhook_signing", "webhook_signing_secret"),
        # HMAC key of the SRS addresses (forwarding), a local 0600 file
        "srs_key": f"{C_SECRETS}/{SRS_KEY}",
        # Token of the internal endpoints of kumomta-api, a local 0600 file
        "internal_token": f"{C_SECRETS}/{INTERNAL_TOKEN}",
    }
    if "redis" in init:
        # Password of the throttle store: a local 0600 file; for a manual
        # store with OpenBao on, the shared secret <path>/cluster_redis
        if settings["cluster_store"] == "manual" and not read_secret(CLUSTER_PASSWORD) \
                and vault_on(settings) and settings["cluster_redis_password_set"]:
            keys["cluster_redis_password"] = keysource(settings, "cluster_redis", CLUSTER_PASSWORD)
        elif read_secret(CLUSTER_PASSWORD):
            keys["cluster_redis_password"] = f"{C_SECRETS}/{CLUSTER_PASSWORD}"
    # Passwords granted by ns8-nats and ns8-kafka (a 0600 file, or OpenBao)
    keys.update(kumomta_events.policy_keys(settings))
    generated = (
        "-- Settings read only at startup (a change restarts kumod)\n"
        f"local INIT = {lua_value(init)}\n\n"
        "-- Key sources of the secrets: files under " + C_SECRETS + ",\n"
        "-- or OpenBao/Vault blocks (VAULT_ADDR and VAULT_TOKEN come from the\n"
        "-- environment of kumod, never from this file)\n"
        f"local KEYS = {lua_value(keys)}\n"
    )
    files = {"init.lua": template.replace("--@@GENERATED@@", generated)}
    tsa_init = render_tsa_init(settings, os.path.dirname(template_path))
    if tsa_init:
        files["tsa_init.lua"] = tsa_init
    with open(os.path.join(os.path.dirname(template_path), "acl.toml")) as fp:
        acl = fp.read()
    # HTTP injection by the integration credentials with the inject scope
    for integ in settings["integrations"]:
        if "inject" in (integ.get("scopes") or []):
            acl += ("\n[[acl.\"http_listener/*/api/inject\"]]\nallow = true\n"
                    "privileges = [\"POST\"]\n"
                    f"identity.Individual = {toml_value(integ['name'])}\n")
    files["acl.toml"] = acl

    head = "Generated by ns8-kumomta configure-module: do not edit, changes are overwritten."

    # Inbound (relay_to) domains
    listener_domains = {}
    for route in settings["inbound_routes"]:
        listener_domains[route["domain"]] = {"relay_to": True}
    files["listener_domains.toml"] = toml_dumps(listener_domains, header=head + "\nDomains accepted from anyone and relayed to their inbound route.")

    # Trusted networks: relaying without authentication
    networks = ["127.0.0.0/8", "::1/128"] if settings["trust_loopback"] else []
    networks += list(settings["relay_networks"])
    if offers_cluster_relay(settings):
        cnet, _ = cluster_info()
        if cnet:
            networks.append(normalize_network(cnet))
    seen = []
    for net in networks:
        if net not in seen:
            seen.append(net)
    files["relay_hosts.toml"] = toml_dumps({"networks": seen}, header=head + "\nClients of these networks relay without SMTP AUTH.")

    # Egress sources and pool
    ip_sources, ip_pool, ip_overall, ip_providers, ip_domains = sending_ip_files(settings)
    files["sources.toml"] = toml_dumps({
        "source": ip_sources,
        "pool": sending_pool_members(settings, ip_pool),
    }, header=head)
    # Overall limits of each sending IP, added by get_egress_path_config
    files["ip_limits.toml"] = toml_dumps({"source": ip_overall}, header=head + "\nOverall limits of each sending IP (egress source), all destinations together.")

    # DKIM signing data (format of policy-extras.dkim_sign, plus vault_key)
    base = {"headers": ["From", "To", "Subject", "Date", "MIME-Version", "Content-Type",
                        "Message-ID", "Reply-To", "Cc", "List-Unsubscribe", "List-Unsubscribe-Post"]}
    view = vault_view(settings)
    if view:
        base["vault_mount"] = view["mount"]
        base["vault_path_prefix"] = openbao_secret_path(settings, "dkim", target=view)
        if view["key"]:
            base["vault_key"] = view["key"]
    dkim_domains = {}
    for dom in settings["domains"]:
        entry = {
            "selector": dom["selector"],
            "owner": dom.get("owner") or "",
            "tenant": dom.get("tenant") or "",
            "verified": (dom.get("status") == "verified"),
        }
        if not view:
            entry["filename"] = f"{C_DKIM}/{dom['domain']}/{dom['selector']}.key"
        dkim_domains[dom["domain"]] = entry
    files["dkim_data.toml"] = toml_dumps({"base": base, "domain": dkim_domains}, header=head)

    # Scheduled queues: retention, inbound routes and smarthost
    routes = {}
    for route in settings["inbound_routes"]:
        host = route["host"]
        mx = f"[{host}]" if is_ip_address(host) else host
        routes[route["domain"]] = {"mx_list": [mx], "port": int(route.get("port") or 25)}
    smarthost = {"enabled": bool(settings["smarthost_enabled"])}
    if settings["smarthost_enabled"]:
        host = settings["smarthost_host"]
        smarthost.update({
            "mx_list": [f"[{host}]" if is_ip_address(host) else host],
            "port": int(settings["smarthost_port"]),
            "enable_tls": SMARTHOST_TLS.get(settings["smarthost_tls"], "Required"),
            "username": settings["smarthost_username"],
        })
    files["queues.toml"] = toml_dumps({
        "sink": {"enabled": bool(settings["sink_enabled"])},
        "default": {
            "egress_pool": "default",
            "retry_interval": settings["retry_interval"],
            "max_age": settings["max_age"],
        },
        "smarthost": smarthost,
        "route": routes,
    }, header=head)

    # Traffic shaping, merged over the default shaping.toml of KumoMTA
    shaping = {}
    for rule in settings["shaping"]:
        entry = {"mx_rollup": False}
        for key in ("connection_limit", "max_deliveries_per_connection"):
            if rule.get(key):
                entry[key] = int(rule[key])
        if rule.get("max_message_rate"):
            entry["max_message_rate"] = rule["max_message_rate"]
        shaping[rule["domain"]] = entry
    # Per-IP limits of a destination: provider (and domain) source blocks
    for dname, block in ip_domains.items():
        dentry = shaping.setdefault(dname, {"mx_rollup": False})
        dentry.setdefault("sources", {}).update(block["sources"])
    if ip_providers:
        shaping["provider"] = ip_providers
    files["shaping.toml"] = toml_dumps(shaping, header=head + "\nPer-destination limits, over /opt/kumomta/share/policy-extras/shaping.toml.")

    # Webhook of the log records
    files["webhook.toml"] = toml_dumps({
        "url": settings["webhook_url"],
        "token": bool(settings.get("webhook_token_set")),
        "signing": bool(settings.get("webhook_signing_secret_set")),
    }, header=head)

    # Event streaming: endpoints and user names of the sinks (no secrets);
    # a new grant applies with an epoch bump, the generation tells the
    # cached connections of kumod to reconnect
    files["events.toml"] = toml_dumps(kumomta_events.policy_toml(settings), header=head + (
        "\nEvent streaming of the log records (docs/events.md): NATS JetStream and Kafka sinks."))

    files["submission-guard.toml"] = toml_dumps({
        "version": 1,
        "clustered": clustered(settings),
        "guarded_integrations": {name: True for name in settings["guarded_integrations"]},
        "tenant": settings["tenant_policies"],
        "suppression_url": settings["suppression_url"],
        "rspamd_url": settings["rspamd_url"],
        "rspamd_password": bool(read_secret("rspamd_password")),
    }, header=head)
    # Sending platforms: domain policy of the integration credentials,
    # return path / bounce / feedback domain
    managed = sorted(d["domain"] for d in settings["domains"])
    files["platform.toml"] = toml_dumps({
        "require_verified_domains": bool(settings["require_verified_domains"]),
        "bounce_domain": settings["bounce_domain"],
        "return_path_domains": [f"{RETURN_PATH_PREFIX}.{d}" for d in managed] if settings["bounce_domain"] else [],
    }, header=head + "\nPolicy of the integration credentials (HTTP injection, SMTP), bounce and feedback domains.")

    # Inbound address rules, forwarding destinations and SRS
    files["inbound_rules.toml"] = toml_dumps(inbound_policy_data(settings), header=head + (
        "\nInbound address rules by domain (docs/inbound-routing.md): exact local parts, prefixes and"
        "\nsuffixes (longest first), catch-all; forwarding addresses, SRS domain, ARC sealing key."))
    return files


def write_config(settings, template_path=None, stamp=True):
    """Write the policy directory. Return (changed, restart_required).
    stamp=False leaves the restart stamp to configure-module"""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if settings.get("srs_domain"):
        # Before the policy refers to it: kumod reads it for each SRS address
        ensure_srs_key()
    ensure_internal_token()
    files = render(settings, template_path)
    changed = False
    for name, content in files.items():
        changed |= write_file(os.path.join(CONFIG_DIR, name), content, 0o644)
    # Settings read only at startup, the environment of kumod included
    stamped = {
        "init": init_settings(settings),
        "openbao": write_kumod_env(settings),
    }
    # KumoMTA caches resolved pools and sources separately from the policy
    # epoch. Restart when explicit sources change so existing queues cannot
    # keep selecting a removed address. Rate limits are in other files.
    if settings["sending_ips"]:
        stamped["sources"] = files["sources.toml"]
    # Restart for route or pause changes to return ready mail to the spool.
    # Cap and endpoint edits are applied by the normal policy epoch reload.
    routes = {
        name: "ns8-paused" if policy.get("paused") else policy["pool"]
        for name, policy in settings["tenant_policies"].items()
        if policy.get("paused") or policy.get("pool", "default") != "default"
    }
    if routes:
        stamped["tenant_routes"] = routes
    if clustered(settings):
        # KUMO_NODE_ID of the environment follows the cluster mode, and
        # kumod reads the store password in its init event only
        stamped["clustered"] = True
        stamped["store_generation"] = read_store_info().get("generation", "")
    digest = hashlib.sha256(json.dumps(stamped, sort_keys=True).encode()).hexdigest()
    try:
        with open(RESTART_STAMP) as fp:
            restart = fp.read().strip() != digest
    except FileNotFoundError:
        restart = True
    if restart and stamp:
        write_file(RESTART_STAMP, digest + "\n", 0o600)
    return changed, restart


# --------------------------------------------------------------------------
# Local HTTP API of kumod (127.0.0.1 only, HTTP basic authentication)
# --------------------------------------------------------------------------

def daemon_port():
    """Port of the domain management daemon: the second TCP port"""
    ports = [p for p in os.environ.get("TCP_PORTS", "").split(",") if p]
    return ports[1] if len(ports) > 1 else ""


DOMAINS_EVENT = "kumomta-domains-changed"
DOMAINS_STAMP = ".domains-hash"


def domains_event_data(settings):
    """Sending and inbound domains with their tenant, for ns8-parsedmarc"""
    domains = {}
    for dom in settings["domains"]:
        domains[dom["domain"]] = {"domain": dom["domain"], "tenant": dom.get("tenant") or "",
                                  "sending": True, "inbound": False}
    for rule in settings["inbound_rules"]:
        entry = domains.setdefault(rule["domain"], {"domain": rule["domain"], "tenant": rule.get("tenant") or "",
                                                    "sending": False, "inbound": False})
        entry["inbound"] = True
        entry["tenant"] = entry["tenant"] or rule.get("tenant") or ""
    return {
        "module_id": os.environ.get("MODULE_ID", ""),
        "parsedmarc_module": settings.get("parsedmarc_module") or "",
        "domains": sorted(domains.values(), key=lambda d: d["domain"]),
    }


def publish_domains_changed(settings):
    """Raise kumomta-domains-changed when the domains (or their tenants)
    change: ns8-parsedmarc adds them to the tenant of the same name
    (docs/parsedmarc.md). Best effort: never fails the caller"""
    data = domains_event_data(settings)
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    try:
        with open(DOMAINS_STAMP) as fp:
            if fp.read().strip() == digest:
                return False
    except FileNotFoundError:
        pass
    try:
        with agent.redis_connect(privileged=True) as prdb:
            prdb.publish(f"{os.environ['AGENT_ID']}/event/{DOMAINS_EVENT}", json.dumps(data))
    except Exception as ex:
        log(agent.SD_WARNING + f"Cannot publish {DOMAINS_EVENT}: {ex}")
        return False
    write_file(DOMAINS_STAMP, digest + "\n", 0o600)
    return True


def apply_policy():
    """Render the policy and apply it live (configuration epoch bump), for
    the changes outside configure-module (domain actions, API daemon).
    Settings read at startup do not change there."""
    settings = load_settings()
    changed, _ = write_config(settings, stamp=False)
    publish_domains_changed(settings)
    if changed:
        try:
            api_request("/api/admin/bump-config-epoch", method="POST")
        except Exception as ex:
            log(agent.SD_WARNING + f"Configuration epoch bump failed: {ex}")
    return changed


def api_request(path, method="GET", body=None, timeout=10):
    env = agent.read_envfile(API_ENV)
    url = f"http://127.0.0.1:{os.environ['TCP_PORT']}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    auth = base64.b64encode(f"{env['KUMO_API_USER']}:{env['KUMO_API_PASSWORD']}".encode()).decode()
    req.add_header("Authorization", "Basic " + auth)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = resp.read()
        ctype = resp.headers.get("Content-Type", "")
    if "json" in ctype:
        return json.loads(payload or b"null")
    return payload.decode(errors="replace")


def configure_payload(settings):
    """configure-module input with every setting of settings.json, for
    restore and clone. Secrets are already in the state directory."""
    data = {k: v for k, v in settings.items() if k in DEFAULTS and not k.endswith("_set")}
    data["lets_encrypt"] = False
    data["smtp_users"] = [{"username": name} for name in sorted(read_smtp_users())]
    data["domains"] = [{"domain": d["domain"], "selector": d["selector"], "tenant": d.get("tenant", "")}
                       for d in settings["domains"] if not d.get("owner")]
    integration_fields = ("name", "tenant", "tenant_prefix", "scopes", "max_message_rate", "max_domains",
                          "max_addresses", "max_destinations")
    data["integrations"] = [{key: i[key] for key in integration_fields if key in i}
                            for i in settings["integrations"]]
    return data


# Event streaming of the log records. kumomta_events imports this module:
# the import stays at the end, once every name above exists.
import kumomta_events  # noqa: E402
