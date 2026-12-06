#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Event streaming of the KumoMTA log records (docs/events.md).

Two sinks, each a log hook of init.lua with its own spooled queue:

- ns8_nats: JetStream publish to an ns8-nats instance (role natsclient),
  subject kumomta.<module id>.<record type lowercase>, stream
  KUMOMTA_<MODULE ID>. Mode "nimble", and "ultimate".
- ns8_kafka: Kafka produce to an ns8-kafka instance (role kafkaclient),
  topic events_kafka_topic, key = the message id. Mode "ultimate" with
  events_kafka_mode "direct". In "bridged" mode the NATS stream is copied
  to Kafka by the bridge of ns8-kafka and this module holds no Kafka
  credentials.

The credentials come from the grant-client action of the provider: every
call rotates the password, so the module calls it only when needed (first
use, other provider, other grant parameters, the provider record moved, a
clone or a restore). The password goes to a 0600 file under state/secrets,
or to OpenBao when that is the secret backend; the action output is never
logged. state/events.json keeps what was granted, without secrets.
"""

import hashlib
import json
import os
import re
import secrets

import kumomta_ns8 as kumo

# The agent module as imported by kumomta_ns8 (tests replace it there)
agent = kumo.agent

MODES = ["off", "nimble", "ultimate"]
KAFKA_MODES = ["direct", "bridged"]
SINKS = ["nats", "kafka"]
SERVICES = {"nats": "nats", "kafka": "kafka"}
GRANT_ACTION = "grant-client"     # every call rotates the password
REVOKE_ACTION = "revoke-client"
STATE_FILE = "events.json"        # what was granted, no secrets
SECRET_FILES = {"nats": "events_nats_password", "kafka": "events_kafka_password"}
VAULT_NAMES = {"nats": "events_nats", "kafka": "events_kafka"}
# Log hook names of init.lua and their queues (policy-extras.log_hooks)
HOOKS = {"nats": "ns8_nats", "kafka": "ns8_kafka"}
QUEUES = {sink: f"{name}.log_hook" for sink, name in HOOKS.items()}
RECORD_TYPES = list(kumo.WEBHOOK_RECORD_TYPES)
# Types sent to NATS in ultimate mode when events_nats_types is empty: the
# real-time triggers; Kafka gets the full stream
ULTIMATE_NATS_TYPES = ["Bounce", "TransientFailure", "Feedback", "Rejection"]
KAFKA_PARTITIONS = 3
# The librdkafka of the KumoMTA image is built without OpenSSL and libsasl2:
# SASL/PLAIN is its only SASL mechanism, and zstd is not compiled in
SUPPORTED_KAFKA_MECHANISMS = ["PLAIN"]
KAFKA_COMPRESSION = "lz4"
TOPIC_RE = re.compile(r"^[A-Za-z0-9._-]{1,249}$")

# Settings of the event streaming (defined with the others in kumomta_ns8)
DEFAULTS = {k: v for k, v in kumo.DEFAULTS.items() if k.startswith("events_")}


def log(message):
    kumo.log(message)


# --------------------------------------------------------------------------
# What the settings ask for
# --------------------------------------------------------------------------

def nats_wanted(settings):
    return settings.get("events_mode") in ("nimble", "ultimate") and bool(settings.get("events_nats"))


def kafka_wanted(settings):
    return (settings.get("events_mode") == "ultimate" and settings.get("events_kafka_mode") == "direct"
            and bool(settings.get("events_kafka")))


def wanted(settings, sink):
    return nats_wanted(settings) if sink == "nats" else kafka_wanted(settings)


def wanted_provider(settings, sink):
    return settings.get(f"events_{sink}", "") if wanted(settings, sink) else ""


def nats_types(settings):
    """Record types published to NATS; [] means every type"""
    if settings.get("events_mode") == "ultimate" and settings.get("events_kafka_mode") == "bridged":
        # The bridge copies the stream to Kafka: it must hold every record
        return []
    chosen = [t for t in RECORD_TYPES if t in (settings.get("events_nats_types") or [])]
    if chosen:
        return chosen
    return list(ULTIMATE_NATS_TYPES) if settings.get("events_mode") == "ultimate" else []


def module_id():
    return os.environ.get("MODULE_ID", "")


def subject_prefix():
    return f"kumomta.{module_id()}"


def stream_name():
    return "KUMOMTA_" + re.sub(r"[^A-Z0-9_]", "_", module_id().upper())


def grant_request(settings, sink):
    """Input of grant-client, as in the provider contract"""
    if sink == "nats":
        subjects = [subject_prefix() + ".>"]
        return {
            "publish": subjects,
            "stream": {"name": stream_name(), "subjects": subjects,
                       "max_age_hours": int(settings["events_nats_max_age_hours"]), "max_bytes": 0},
        }
    topic = settings["events_kafka_topic"]
    return {
        "topics": [{"name": topic, "partitions": KAFKA_PARTITIONS,
                    "retention_hours": int(settings["events_kafka_retention_hours"])}],
        "produce": [topic],
        "consume": [],
        "group_prefix": "",
    }


def request_digest(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()[:16]


def record_endpoint(record):
    return f"{record.get('host', '')}:{record.get('port', '')}"


def record_mechanisms(record):
    return [m.strip().upper() for m in str(record.get("sasl_mechanism") or "").split(",") if m.strip()]


def supported_mechanism(names):
    for name in names:
        if name.upper() in SUPPORTED_KAFKA_MECHANISMS:
            return name.upper()
    return ""


# --------------------------------------------------------------------------
# Validation (configure-module/01validate)
# --------------------------------------------------------------------------

def validation_errors(settings, current, records=None):
    """[(field, value, code)] of the event streaming settings. records is
    {sink: {module_id: record}}; read from Redis when None. A provider is
    looked up only when it changes or the sink is turned on, so a restore
    or a clone does not fail while the provider is away."""
    errors = []
    mode = settings.get("events_mode")
    if mode not in MODES:
        return [("events_mode", mode, "invalid_events_mode")]
    if settings.get("events_kafka_mode") not in KAFKA_MODES:
        errors.append(("events_kafka_mode", settings.get("events_kafka_mode"), "invalid_events_kafka_mode"))
    for rtype in settings.get("events_nats_types") or []:
        if rtype not in RECORD_TYPES:
            errors.append(("events_nats_types", rtype, "invalid_record_type"))
    for field in ("events_nats_max_age_hours", "events_kafka_retention_hours"):
        try:
            if int(settings[field]) < 1:
                errors.append((field, settings[field], "invalid_hours"))
        except (TypeError, ValueError):
            errors.append((field, settings[field], "invalid_hours"))
    topic = settings.get("events_kafka_topic") or ""
    if not TOPIC_RE.match(topic) or topic in (".", ".."):
        errors.append(("events_kafka_topic", topic, "invalid_topic"))
    if mode == "off":
        return errors

    def lookup(sink):
        if records is not None:
            return records.get(sink) or {}
        try:
            return kumo.service_records(SERVICES[sink])
        except Exception as ex:
            log(agent.SD_WARNING + f"Cannot read the {sink} service records: {ex}")
            return {}

    checks = [("nats", "events_nats", "nats_not_found")]
    if mode == "ultimate":
        checks.append(("kafka", "events_kafka", "kafka_not_found"))
    for sink, field, missing in checks:
        provider = settings.get(field) or ""
        if not provider:
            errors.append((field, "", "required"))
            continue
        if not kumo.MODULE_ID_RE.match(provider):
            errors.append((field, provider, "invalid_instance"))
            continue
        turned_on = current.get("events_mode") == "off" or (
            sink == "kafka" and current.get("events_mode") != "ultimate")
        direct = sink == "kafka" and settings.get("events_kafka_mode") == "direct"
        direct_on = direct and current.get("events_kafka_mode") != "direct"
        if provider == current.get(field) and not turned_on and not direct_on:
            continue
        record = lookup(sink).get(provider)
        if not record:
            errors.append((field, provider, missing))
        elif direct and not supported_mechanism(record_mechanisms(record) or ["SCRAM-SHA-512"]):
            # Direct mode: kumod must speak a SASL mechanism of the broker
            errors.append(("events_kafka_mode", provider, "kafka_mechanism_unsupported"))
    return errors


# --------------------------------------------------------------------------
# State and secrets
# --------------------------------------------------------------------------

def load_state():
    try:
        with open(STATE_FILE) as fp:
            data = json.load(fp)
            return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state):
    kumo.write_file(STATE_FILE, json.dumps(state, indent=1, sort_keys=True) + "\n", 0o644)


def backend_signature(settings):
    view = kumo.vault_view(settings)
    return list(kumo.view_signature(view)) if view else None


def store_password(settings, sink, value):
    """Store a granted password: OpenBao when it is the secret backend
    (falls back to the 0600 file if the write fails), else the 0600 file.
    Return the location for the state."""
    if kumo.vault_on(settings):
        try:
            kumo.openbao_write(settings, kumo.openbao_secret_path(settings, VAULT_NAMES[sink]), value)
            kumo.remove_secret(SECRET_FILES[sink])
            return {"store": "openbao", "backend": backend_signature(settings)}
        except RuntimeError as ex:
            log(agent.SD_WARNING + f"Cannot write the {sink} credentials to OpenBao, keeping a local copy: {ex}")
    kumo.write_secret(SECRET_FILES[sink], value)
    return {"store": "file"}


def password_available(settings, sink, entry):
    if kumo.read_secret(SECRET_FILES[sink]):
        return True
    return bool(entry and entry.get("store") == "openbao" and kumo.vault_on(settings)
                and entry.get("backend") == backend_signature(settings))


def keysource(settings, sink, entry=None):
    """KeySource of the password for KumoMTA, or None when unavailable"""
    entry = load_state().get(sink) if entry is None else entry
    if not entry:
        return None
    if kumo.read_secret(SECRET_FILES[sink]):
        return f"{kumo.C_SECRETS}/{SECRET_FILES[sink]}"
    if password_available(settings, sink, entry):
        return kumo.keysource(settings, VAULT_NAMES[sink], SECRET_FILES[sink])
    return None


def forget(sink, state):
    kumo.remove_secret(SECRET_FILES[sink])
    state.pop(sink, None)


# --------------------------------------------------------------------------
# grant-client / revoke-client of the providers
# --------------------------------------------------------------------------

class GrantError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def run_task(provider, action, data):
    import agent.tasks
    return agent.tasks.run(agent_id=f"module/{provider}", action=action, data=data,
                           extra={"isNotificationHidden": True})


def grant(settings, sink, provider, record, state):
    """Call grant-client of the provider and store the credentials. The
    task output holds the password: it is never logged. Raises GrantError."""
    request = grant_request(settings, sink)
    try:
        ret = run_task(provider, GRANT_ACTION, request)
    except Exception as ex:
        raise GrantError("grant_failed", f"{GRANT_ACTION} of {provider} failed: {type(ex).__name__}") from None
    if ret.get("exit_code") != 0:
        raise GrantError("grant_failed", f"{GRANT_ACTION} of {provider} failed (exit code {ret.get('exit_code')})")
    output = ret.get("output") or {}
    if not isinstance(output, dict) or not output.get("password") or not output.get("username"):
        raise GrantError("grant_invalid", f"{GRANT_ACTION} of {provider} returned no credentials")
    entry = {
        "module_id": provider,
        "granted_to": module_id(),
        "granted_uuid": os.environ.get("MODULE_UUID", ""),
        "username": str(output["username"]),
        "endpoint": record_endpoint(record),
        "request": request_digest(request),
        "generation": secrets.token_hex(8),
        "granted_at": kumo.utcnow(),
    }
    if sink == "nats":
        servers = [s for s in (output.get("servers") or []) if isinstance(s, str) and s]
        if not servers:
            servers = [record.get("url") or f"nats://{record_endpoint(record)}"]
        stream = output.get("stream") if isinstance(output.get("stream"), dict) else {}
        entry.update({
            "servers": servers,
            "tls": bool(output.get("tls")) or kumo._truthy(record.get("tls", "")),
            "stream": str(stream.get("name") or stream_name()),
        })
    else:
        bootstrap = [s for s in (output.get("bootstrap_servers") or []) if isinstance(s, str) and s]
        if not bootstrap:
            bootstrap = [record.get("bootstrap") or record_endpoint(record)]
        offered = []
        for value in (output.get("mechanisms"), output.get("mechanism"), record.get("sasl_mechanism")):
            if isinstance(value, list):
                offered += [str(v) for v in value]
            elif value:
                offered += str(value).split(",")
        mechanism = supported_mechanism([m.strip() for m in offered if m.strip()])
        if not mechanism:
            # Nothing kumod can use: drop the grant at once
            revoke(sink, provider)
            raise GrantError("kafka_mechanism_unsupported",
                             f"{provider} offers no SASL mechanism of KumoMTA ({', '.join(SUPPORTED_KAFKA_MECHANISMS)})")
        entry.update({
            "bootstrap_servers": bootstrap,
            "mechanism": mechanism,
            "security_protocol": str(output.get("security_protocol") or record.get("security_protocol")
                                     or "SASL_PLAINTEXT"),
            "topic": settings["events_kafka_topic"],
        })
    entry.update(store_password(settings, sink, output["password"]))
    state[sink] = entry
    return entry


def revoke(sink, provider):
    """Best effort: drop the client of this module (the provider also drops
    it on module-removed)"""
    try:
        ret = run_task(provider, REVOKE_ACTION, {})
        if ret.get("exit_code") != 0:
            log(agent.SD_WARNING + f"{REVOKE_ACTION} of {provider} ({sink}) failed (exit code {ret.get('exit_code')})")
    except Exception as ex:
        log(agent.SD_WARNING + f"{REVOKE_ACTION} of {provider} ({sink}) failed: {ex}")


def grant_reason(settings, sink, entry, record):
    """Why the credentials must be granted again, or "" """
    if not entry:
        return "missing"
    if entry.get("module_id") != settings[f"events_{sink}"]:
        return "provider_changed"
    if entry.get("granted_to") != module_id() or entry.get("granted_uuid", "") != os.environ.get("MODULE_UUID", ""):
        return "new_instance"   # clone or restore: own credentials
    if not password_available(settings, sink, entry):
        return "password_missing"
    if entry.get("request") != request_digest(grant_request(settings, sink)):
        return "parameters_changed"
    if record and entry.get("endpoint") != record_endpoint(record):
        return "provider_moved"
    return ""


def reconcile(settings, fetch=True, records=None):
    """Bring the credentials in line with the settings: revoke what is no
    longer wanted (another provider, Kafka bridged, events off), grant what
    is missing or stale. Never raises: a failure is a warning, the MTA keeps
    sending and the hook keeps its records spooled. Return (changed,
    warnings); warnings are {"id", "items"} like the other configure
    warnings."""
    state = load_state()
    before = json.dumps(state, sort_keys=True)
    warnings = []
    for sink in SINKS:
        entry = state.get(sink)
        provider = wanted_provider(settings, sink)
        if entry and entry.get("module_id") != provider:
            # Switching provider, or the sink is off: the old provider
            # forgets this client (a new instance never revokes the grant
            # of the instance it was cloned from)
            if entry.get("username") and entry.get("granted_to") == module_id() \
                    and entry.get("granted_uuid", "") == os.environ.get("MODULE_UUID", ""):
                revoke(sink, entry["module_id"])
            forget(sink, state)
            entry = None
        if not provider:
            continue
        if records is not None:
            record = (records.get(sink) or {}).get(provider)
        else:
            try:
                record = kumo.service_records(SERVICES[sink]).get(provider)
            except Exception as ex:
                log(agent.SD_WARNING + f"Cannot read the {sink} service records: {ex}")
                record = None
        if not record:
            if entry:
                entry["error"] = "provider_not_found"
            warnings.append({"id": "events_provider_not_found", "items": [provider]})
            continue
        reason = grant_reason(settings, sink, entry, record)
        if not reason:
            if entry and entry.get("error"):
                entry.pop("error")
            continue
        if not fetch:
            continue
        try:
            grant(settings, sink, provider, record, state)
            log(f"Event streaming: {sink} credentials granted by {provider} ({reason})")
        except GrantError as ex:
            log(agent.SD_WARNING + f"Event streaming: {ex}")
            if reason in ("provider_moved", "parameters_changed") and entry:
                entry["error"] = ex.code      # keep the working credentials
            else:
                state[sink] = {"module_id": provider, "granted_to": module_id(),
                               "granted_uuid": os.environ.get("MODULE_UUID", ""), "error": ex.code}
                kumo.remove_secret(SECRET_FILES[sink])
            warnings.append({"id": "events_" + ex.code, "items": [provider]})
    changed = json.dumps(state, sort_keys=True) != before
    if changed:
        save_state(state)
    return changed, warnings


def revoke_all():
    """destroy-module: revoke every grant of this instance"""
    state = load_state()
    for sink in SINKS:
        entry = state.get(sink)
        if entry and entry.get("module_id") and entry.get("username") \
                and entry.get("granted_to") == module_id():
            revoke(sink, entry["module_id"])
        forget(sink, state)
    save_state(state)


# --------------------------------------------------------------------------
# Policy (init.lua INIT flags, KEYS, events.toml)
# --------------------------------------------------------------------------

def init_flags(settings):
    """Hooks declared in init.lua: a change restarts kumod (log hooks are
    configured in pre_init). Credentials and endpoints are not part of it:
    they apply with a configuration epoch bump."""
    return {"nats": nats_wanted(settings), "kafka": kafka_wanted(settings)}


def policy_keys(settings):
    keys = {}
    state = load_state()
    for sink in SINKS:
        if not wanted(settings, sink):
            continue
        source = keysource(settings, sink, state.get(sink))
        if source:
            keys[f"events_{sink}_password"] = source
    return keys


def policy_toml(settings):
    """events.toml: connection settings of the sinks, no secrets"""
    state = load_state()
    data = {}
    if nats_wanted(settings):
        entry = state.get("nats") or {}
        types = nats_types(settings)
        data["nats"] = {
            "ready": bool(entry.get("username")) and password_available(settings, "nats", entry),
            "servers": list(entry.get("servers") or []),
            "tls": bool(entry.get("tls")),
            "username": entry.get("username") or "",
            "client_name": f"kumomta-{module_id()}",
            "subject_prefix": subject_prefix(),
            "generation": entry.get("generation") or "",
            "all_types": not types,
            "types": {t: True for t in types},
        }
    if kafka_wanted(settings):
        entry = state.get("kafka") or {}
        data["kafka"] = {
            "ready": bool(entry.get("username")) and password_available(settings, "kafka", entry),
            "bootstrap_servers": ",".join(entry.get("bootstrap_servers") or []),
            "security_protocol": entry.get("security_protocol") or "SASL_PLAINTEXT",
            "sasl_mechanism": entry.get("mechanism") or "PLAIN",
            "username": entry.get("username") or "",
            "client_id": f"kumomta-{module_id()}",
            "topic": entry.get("topic") or settings["events_kafka_topic"],
            "compression": KAFKA_COMPRESSION,
            "generation": entry.get("generation") or "",
        }
    return data


# --------------------------------------------------------------------------
# Status (get-configuration, get-queue-status), no secrets
# --------------------------------------------------------------------------

def status(settings):
    state = load_state()
    out = {}
    for sink in SINKS:
        entry = state.get(sink) or {}
        item = {
            "enabled": wanted(settings, sink),
            "module_id": wanted_provider(settings, sink),
            "ready": bool(entry.get("username")) and password_available(settings, sink, entry),
            "granted_at": entry.get("granted_at") or "",
            "error": entry.get("error") or "",
            "queue": QUEUES[sink],
        }
        if sink == "nats":
            item.update({"servers": list(entry.get("servers") or []), "stream": entry.get("stream") or "",
                         "subject_prefix": subject_prefix(),
                         "types": nats_types(settings) if nats_wanted(settings) else []})
        else:
            item.update({"bootstrap_servers": list(entry.get("bootstrap_servers") or []),
                         "topic": entry.get("topic") or "", "mechanism": entry.get("mechanism") or ""})
        out[sink] = item
    return out


def provider_list(service):
    """Instances of a provider service for the UI pickers, no secrets"""
    rdb = agent.redis_connect(use_replica=True)
    found = []
    for rec in agent.list_service_providers(rdb, service, "tcp"):
        mid = rec.get("module_id") or ""
        if not mid:
            continue
        found.append({
            "module_id": mid,
            "node": str(rec.get("node") or rec.get("node_id") or ""),
            "ui_name": rec.get("ui_name") or "",
            "endpoint": record_endpoint(rec),
        })
    return sorted(found, key=lambda r: r["module_id"])


# --------------------------------------------------------------------------
# Events of the providers
# --------------------------------------------------------------------------

def provider_event(sink, event):
    """service-<nats|kafka>-changed (or <nats|kafka>-changed): the record of
    a provider changed. Return True when this instance must apply its
    policy again (credentials granted again)."""
    settings = kumo.load_settings()
    provider = wanted_provider(settings, sink)
    if not provider or (event.get("module_id") or "") != provider:
        return False
    changed, _ = reconcile(settings, fetch=True)
    return changed


def module_removed(event):
    """A provider was removed: forget its credentials (it dropped the
    client). Return True when the policy must be applied again."""
    removed = event.get("module") or event.get("module_id") or ""
    if not removed:
        return False
    state = load_state()
    hit = False
    for sink in SINKS:
        if (state.get(sink) or {}).get("module_id") == removed:
            forget(sink, state)
            state[sink] = {"module_id": removed, "granted_to": module_id(),
                           "granted_uuid": os.environ.get("MODULE_UUID", ""), "error": "provider_not_found"}
            hit = True
    if hit:
        save_state(state)
    return hit
