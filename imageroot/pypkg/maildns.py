#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""Mail domains of a mail module and their DNS records.

The same file is in ns8-mailcow, ns8-carbonio and ns8-postal
(imageroot/pypkg/maildns.py). The module collects its domains and the
records each one needs; this library then:

- keeps them in state/mail-domains.json, which the list-domains action
  reads (public values only: DKIM public keys, host names, policies);
- raises dmarc-domains-changed when the domains or their tenants change,
  for ns8-parsedmarc (tenant domains) and ns8-checkdmarc (monitoring);
- writes the records through ns8-dnshelper, when the administrator turned
  that on and dnshelper manages the zone and lets the module write there.

A record is {"check", "required", "type", "name", "value", "purpose",
"policy"}. "name" is the full host name, "value" the record data in zone
file form without quotes (TXT) and without final dots (host names).
"policy" decides what the publication may do:

- "replace": the module owns the record (DKIM key at its selector): the
  values of the same type at that name that start like it are replaced;
- "create": the record is added when the name has no record of that type
  (for TXT: none starting like it, so SPF and DMARC records written by
  hand are kept); a different value is reported, never changed;
- "manual": listed for the administrator, never written (an MX record of
  a domain that may receive its mail elsewhere).

Only the standard library and the NS8 agent library are used.
"""

import hashlib
import json
import os
import re
import time

STATE_FILE = "mail-domains.json"
SYNC_SERVICE = "mail-domains.service"   # runs bin/sync-mail-domains (mail-domains.timer: every 15 minutes)
HOST_TYPES = {"CNAME", "MX", "SRV", "NS"}
EVENT = "dmarc-domains-changed"
REPUBLISH_SECONDS = 86400


#
# Settings (configure-module / get-configuration fields, stored in the
# module environment: none of them is a secret)
#

SETTINGS = {
    "parsedmarc_module": "",    # ns8-parsedmarc instance for the tenant domains and the report addresses
    "dmarc_tenant": "",         # parsedmarc tenant of the domains ('' : not synced, unless the module has its own)
    "dns_publish": False,       # write the records through ns8-dnshelper
    "dmarc_policy": "none",     # p= of a DMARC record that is created
    "dmarc_rua": "",            # report addresses of a created DMARC record ('' : those of parsedmarc_module)
    "tls_rpt_rua": "",          # report addresses of a created TLS-RPT record ('' : those of parsedmarc_module, 'none': no record)
}
DMARC_POLICIES = ("none", "quarantine", "reject")
MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9-]*[0-9]+$")
ADDRESS_RE = re.compile(r"^(mailto:)?[^@\s,;]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$|^https://\S+$")
TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@-]{0,63}$")


def env_name(key):
    return "MAILDNS_" + key.upper()


def settings_from_env(environ=None):
    environ = os.environ if environ is None else environ
    settings = {}
    for key, default in SETTINGS.items():
        value = environ.get(env_name(key))
        if value is None:
            settings[key] = default
        elif isinstance(default, bool):
            settings[key] = value.lower() in ("1", "true", "yes")
        else:
            settings[key] = value
    return settings


def merge_settings(current, data):
    """The settings after a configure-module input: a field left out keeps
    its value"""
    merged = dict(current)
    for key, default in SETTINGS.items():
        if key in data:
            merged[key] = bool(data[key]) if isinstance(default, bool) else str(data[key] or "").strip()
    return merged


def validation_errors(data):
    """[(field, error code, value)] of the fields of SETTINGS in data"""
    errors = []
    module = data.get("parsedmarc_module")
    if module and not MODULE_ID_RE.match(module):
        errors.append(("parsedmarc_module", "invalid_module_id", module))
    tenant = data.get("dmarc_tenant")
    if tenant and not TENANT_RE.match(tenant):
        errors.append(("dmarc_tenant", "invalid_tenant", tenant))
    policy = data.get("dmarc_policy")
    if policy is not None and policy not in DMARC_POLICIES:
        errors.append(("dmarc_policy", "invalid_dmarc_policy", policy))
    for key in ("dmarc_rua", "tls_rpt_rua"):
        if key == "tls_rpt_rua" and str(data.get(key) or "").strip().lower() == "none":
            continue
        for address in str(data.get(key) or "").split(","):
            if address.strip() and not ADDRESS_RE.match(address.strip()):
                errors.append((key, "invalid_report_address", address.strip()))
    return errors


def store_settings(set_env, settings):
    for key in SETTINGS:
        set_env(env_name(key), settings[key])


def report_addresses(settings, runner=None):
    """(DMARC rua, TLS-RPT rua) for the records this module creates: the
    explicit settings, else the report addresses of parsedmarc_module
    (get-configuration, report_addresses)"""
    dmarc = mailto(settings.get("dmarc_rua", ""))
    no_tls = str(settings.get("tls_rpt_rua", "")).strip().lower() == "none"
    tls = "" if no_tls else mailto(settings.get("tls_rpt_rua", ""))
    module = settings.get("parsedmarc_module")
    if (not dmarc or (not tls and not no_tls)) and module and runner:
        try:
            result = runner(agent_id=f"module/{module}", action="get-configuration", data={},
                            extra={"isNotificationHidden": True})
            addresses = (result.get("output") or {}).get("report_addresses") or {}
        except Exception:
            addresses = {}
        dmarc = dmarc or mailto(addresses.get("dmarc", ""))
        tls = "" if no_tls else (tls or mailto(addresses.get("tls", "")))
    return dmarc, tls


#
# Records
#

def record(check, rtype, name, value, purpose, required=True, policy="create"):
    return {"check": check, "required": bool(required), "type": rtype.upper(),
            "name": name.lower().rstrip("."), "value": value, "purpose": purpose, "policy": policy}


def dmarc_value(policy="none", rua="", ruf=""):
    value = f"v=DMARC1; p={policy}"
    if rua:
        value += f"; rua={rua}"
    if ruf:
        value += f"; ruf={ruf}"
    return value


def mailto(addresses):
    """'a@x, b@y' or a list -> 'mailto:a@x,mailto:b@y' ('' for none)"""
    if isinstance(addresses, str):
        addresses = [a.strip() for a in addresses.split(",")]
    items = []
    for address in addresses or []:
        address = (address or "").strip()
        if not address:
            continue
        items.append(address if address.startswith(("mailto:", "https:")) else "mailto:" + address)
    return ",".join(items)


def mail_records(domain, host, spf="", dkim=(), mx=True, dmarc="", tls_rpt_rua="", autoconfig=False):
    """The usual records of a mail domain served by host. dkim: (selector,
    value) pairs. Returns a list of records."""
    domain = domain.lower().rstrip(".")
    host = host.lower().rstrip(".")
    records = []
    if mx:
        records.append(record("mx", "MX", domain, f"10 {host}", "Mail for the domain is delivered to the server"))
    if spf:
        records.append(record("spf", "TXT", domain, spf, "SPF: the servers allowed to send for the domain"))
    for selector, value in dkim:
        records.append(record("dkim", "TXT", f"{selector}._domainkey.{domain}", value,
                              "DKIM public key: receivers verify the signature of the messages",
                              policy="replace"))
    records.append(record("dmarc", "TXT", f"_dmarc.{domain}", dmarc or dmarc_value(),
                          "DMARC policy and the address of the aggregate reports"))
    if tls_rpt_rua:
        records.append(record("tls_rpt", "TXT", f"_smtp._tls.{domain}", f"v=TLSRPTv1; rua={tls_rpt_rua}",
                              "SMTP TLS reports (RFC 8460)", required=False))
    if autoconfig:
        for name in ("autoconfig", "autodiscover"):
            records.append(record("autoconfig", "CNAME", f"{name}.{domain}", host,
                                  "Mail clients find their settings", required=False))
        records.append(record("autoconfig", "SRV", f"_autodiscover._tcp.{domain}", f"0 1 443 {host}",
                              "Mail clients find their settings (Outlook)", required=False))
    return records


#
# Comparing values
#

def norm(rtype, value):
    value = " ".join(str(value or "").split())
    if rtype in HOST_TYPES:
        return " ".join(part.rstrip(".") for part in value.lower().split(" "))
    if rtype == "TXT":
        # dnshelper gives TXT as one plain string; remove the quotes of a
        # zone-file value, if any
        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1].replace('" "', "")
        return value
    return value.lower()


def txt_prefix(value):
    """'v=spf1 ...' -> 'v=spf1', 'v=DKIM1; k=rsa; ...' -> 'v=dkim1'"""
    first = norm("TXT", value).split(" ")[0].split(";")[0]
    return first.lower()


def same_kind(rec_type, rec_value, other_type, other_value):
    if rec_type != other_type:
        return False
    if rec_type == "TXT":
        return txt_prefix(rec_value) == txt_prefix(other_value)
    return True


def to_dnshelper(rtype, value):
    """Record data as dnshelper takes it: absolute host names"""
    if rtype == "CNAME" or rtype == "NS":
        return value.rstrip(".") + "."
    if rtype == "MX":
        prio, target = value.split(" ", 1)
        return f"{prio} {target.rstrip('.')}."
    if rtype == "SRV":
        parts = value.split(" ")
        return " ".join(parts[:3] + [parts[3].rstrip(".") + "."])
    return value


def relative(name, zone):
    name = name.lower().rstrip(".")
    zone = zone.lower().rstrip(".")
    if name == zone:
        return "@"
    if name.endswith("." + zone):
        return name[:-len(zone) - 1]
    return None


def plan_zone(zone, records, existing):
    """What publishing records in zone needs, given the existing records
    (dnshelper form: name relative, data). Returns (remove, add, results)
    where results has one {"name", "type", "status", "detail"} per record:
    in_sync, added, replaced, differs, conflict."""
    remove, add, results = [], [], []
    for rec in records:
        rel = relative(rec["name"], zone)
        if rel is None or rec.get("policy") == "manual":
            continue
        rtype = rec["type"]
        wanted = norm(rtype, rec["value"])
        at_name = [e for e in existing if (e.get("name") or "@").lower() == rel]
        result = {"name": rec["name"], "type": rtype, "check": rec["check"]}
        if rtype == "CNAME":
            others = [e for e in at_name if e.get("type") != "CNAME"]
            if others:
                results.append(dict(result, status="conflict",
                                    detail="the name has other records: a CNAME cannot be added"))
                continue
        elif any(e.get("type") == "CNAME" for e in at_name):
            results.append(dict(result, status="conflict", detail="the name is a CNAME"))
            continue
        kind = [e for e in at_name if same_kind(rtype, rec["value"], e.get("type"), e.get("data"))]
        if any(norm(rtype, e.get("data")) == wanted for e in kind) and \
                (rec["policy"] != "replace" or len(kind) == 1):
            results.append(dict(result, status="in_sync"))
            continue
        new = {"name": rel, "type": rtype, "data": to_dnshelper(rtype, rec["value"])}
        if not kind:
            add.append(new)
            results.append(dict(result, status="added"))
        elif rec["policy"] == "replace":
            for e in kind:
                if norm(rtype, e.get("data")) != wanted:
                    remove.append({k: e[k] for k in ("name", "type", "data") if k in e})
            if not any(norm(rtype, e.get("data")) == wanted for e in kind):
                add.append(new)
            results.append(dict(result, status="replaced"))
        else:
            results.append(dict(result, status="differs",
                                detail="published value: " + "; ".join(norm(rtype, e.get("data")) for e in kind)))
    return remove, add, results


#
# State and event
#

def read_state(path=STATE_FILE):
    try:
        with open(path) as fp:
            state = json.load(fp)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state, path=STATE_FILE):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fp:
        json.dump(state, fp, indent=1, sort_keys=True)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def domains_digest(domains):
    """Digest of the domain list and tenants (what the event carries)"""
    items = sorted((d["domain"], d.get("tenant", "")) for d in domains)
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def records_digest(domains):
    items = sorted((r["name"], r["type"], r["value"], r["policy"]) for d in domains for r in d["records"])
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def event_payload(module_id, domains, parsedmarc_module=""):
    return {
        "module_id": module_id,
        "parsedmarc_module": parsedmarc_module or "",
        "domains": [{"domain": d["domain"], "tenant": d.get("tenant", "")} for d in domains],
    }


def publish_event(rdb, agent_id, payload):
    rdb.publish(f"{agent_id}/event/{EVENT}", json.dumps(payload))


#
# ns8-dnshelper
#

def dnshelper_instance(rdb):
    """agent id of the default dnshelper instance, or '' if there is none"""
    module_id = rdb.get("cluster/default_instance/dnshelper")
    return f"module/{module_id}" if module_id else ""


class DnsHelper:
    """Calls to dnshelper. run(action, data) -> (output, error code or '')"""

    def __init__(self, agent_id, runner):
        self.agent_id = agent_id
        self.runner = runner

    def call(self, action, data):
        result = self.runner(agent_id=self.agent_id, action=action, data=data,
                             extra={"isNotificationHidden": True})
        if result.get("exit_code") == 0:
            return result.get("output") or {}, ""
        output = result.get("output")
        code = ""
        if isinstance(output, list) and output and isinstance(output[0], dict):
            code = output[0].get("error") or ""
        elif isinstance(output, dict):
            code = output.get("error") or ""
        return None, code or "failed"


def publish(helper, domains, dry_run=False, label="", only=None):
    """Write the records of domains (or of the domains in only) through
    dnshelper. Returns {domain: {"zone", "status", "detail", "records"}}
    with status: published, in_sync, dry_run, unmanaged, not_permitted,
    error."""
    report = {}
    by_zone = {}
    for d in domains:
        if only and d["domain"] not in only:
            continue
        info, error = helper.call("has-zone", {"name": d["domain"]})
        if error:
            report[d["domain"]] = {"zone": "", "status": "error", "detail": error, "records": []}
            continue
        if not info.get("managed"):
            report[d["domain"]] = {"zone": "", "status": "unmanaged",
                                   "detail": "dnshelper does not manage a zone of this domain", "records": []}
            continue
        zone = info.get("zone", "")
        if not info.get("allowed") or info.get("access") not in (None, "write"):
            report[d["domain"]] = {"zone": zone, "status": "not_permitted",
                                   "detail": "no dnshelper access rule lets this module write in the zone",
                                   "records": []}
            continue
        by_zone.setdefault(zone, []).append(d)

    for zone, zone_domains in sorted(by_zone.items()):
        records = [r for d in zone_domains for r in d["records"]]
        current, error = helper.call("get-records", {"zone": zone})
        if error:
            for d in zone_domains:
                report[d["domain"]] = {"zone": zone, "status": "error", "detail": error, "records": []}
            continue
        remove, add, results = plan_zone(zone, records, current.get("records") or [])
        status = "in_sync"
        detail = ""
        if remove or add:
            data = {"zone": zone, "remove": remove, "add": add, "dry_run": bool(dry_run)}
            if label:
                data["label"] = label
            if not remove:
                data.pop("remove")
            if not add:
                data.pop("add")
            _, error = helper.call("apply-changes", data)
            if error:
                status, detail = "error", error
            else:
                status = "dry_run" if dry_run else "published"
        for d in zone_domains:
            names = {r["name"] for r in d["records"]}
            report[d["domain"]] = {"zone": zone, "status": status, "detail": detail,
                                   "records": [r for r in results if r["name"] in names]}
    return report


#
# One synchronization
#

def sync(domains, settings, rdb, agent_id, module_id, runner, force=False, dry_run=False, now=None, path=STATE_FILE):
    """Store the domains, raise the event when they changed, publish the
    records when dns_publish is on and they changed (or force, or once a
    day). settings: {"parsedmarc_module", "dns_publish"}. Returns the new
    state."""
    now = time.time() if now is None else now
    state = read_state(path)
    digest = domains_digest(domains)
    rdigest = records_digest(domains)
    new = {
        "domains": domains,
        "updated": int(now),
        "domains_digest": digest,
        "records_digest": rdigest,
        "event_digest": state.get("event_digest", ""),
        "dns": state.get("dns", {}),
    }
    event_key = digest + "|" + (settings.get("parsedmarc_module") or "")
    if force or state.get("event_digest") != event_key:
        publish_event(rdb, agent_id, event_payload(module_id, domains, settings.get("parsedmarc_module")))
        new["event_digest"] = event_key
    dns = state.get("dns") or {}
    if settings.get("dns_publish"):
        due = (force or dry_run or dns.get("records_digest") != rdigest
               or now - dns.get("time", 0) >= REPUBLISH_SECONDS)
        if due:
            helper_id = dnshelper_instance(rdb)
            if not helper_id:
                report = {d["domain"]: {"zone": "", "status": "error", "detail": "dnshelper_missing",
                                        "records": []} for d in domains}
            else:
                report = publish(DnsHelper(helper_id, runner), domains, dry_run=dry_run,
                                 label=f"{module_id} mail domains")
            if dry_run:
                new["dns_preview"] = report
            else:
                new["dns"] = {"time": int(now), "records_digest": rdigest, "domains": report}
    elif dns:
        new["dns"] = {}
    write_state(new, path)
    return new


def list_domains_output(state, settings):
    """Output of the list-domains action: no secrets, only public values"""
    dns = (state.get("dns") or {}).get("domains") or {}
    out = []
    for d in state.get("domains") or []:
        item = {
            "domain": d["domain"],
            "tenant": d.get("tenant", ""),
            "records": [{k: r[k] for k in ("check", "required", "type", "name", "value", "purpose", "policy")}
                        for r in d["records"]],
        }
        if d["domain"] in dns:
            item["dns"] = dns[d["domain"]]
        out.append(item)
    return {
        "domains": out,
        "updated": state.get("updated", 0),
        "dns_publish": bool(settings.get("dns_publish")),
        "dns_published": (state.get("dns") or {}).get("time", 0),
        "parsedmarc_module": settings.get("parsedmarc_module") or "",
        "settings": {k: settings.get(k, v) for k, v in SETTINGS.items()},
    }
