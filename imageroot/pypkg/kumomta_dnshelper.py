#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Zone health of the MX and sending domains, from ns8-dnshelper.

dnshelper runs the health checks (delegation, name servers, serial, DNSSEC and
the records a module asked to watch) and publishes
"dnshelper-zone-health-changed" with {"zone", "status", "previous"} when a
zone's status changes after hysteresis. This helper reads the results with
get-zone-health, keeps the relevant ones in state/zone-health.json and warns
in the journal about a dead zone.

The statuses are ok, warning, failed and unknown. "unknown" is not a failure:
nothing was checked yet, or the node itself cannot reach DNS.
"""

import json
import os
import sys

import agent

STATE_FILE = "zone-health.json"
EVENT = "dnshelper-zone-health-changed"


def instance():
    """The installed dnshelper module, or "" (never hardcode its id)."""
    rdb = agent.redis_connect(use_replica=True)
    for module_id in sorted((rdb.hgetall("cluster/module_node") or {})):
        if module_id.startswith("dnshelper"):
            return module_id
    return ""


def call(action, data):
    module_id = instance()
    if not module_id:
        raise RuntimeError("no dnshelper module is installed")
    res = agent.tasks.run(agent_id=f"module/{module_id}", action=action, data=data,
                          extra={"isNotificationHidden": True})
    if res.get("exit_code") != 0:
        raise RuntimeError(f"dnshelper {action} failed: {res.get('output')}")
    return res.get("output") or {}


def load_settings():
    with open("settings.json", encoding="utf-8") as fp:
        return json.load(fp)


def sending_zones(settings):
    """{zone: selector} of the domains this module sends mail for."""
    zones = {}
    for item in settings.get("domains") or []:
        domain = (item.get("domain") or "").strip().lower()
        if domain:
            zones[domain] = item.get("selector") or "default"
    return zones


def watched_records(selector):
    return [
        {"name": "@", "type": "MX"},
        {"name": "@", "type": "TXT"},          # SPF
        {"name": "_dmarc", "type": "TXT"},
        {"name": f"{selector}._domainkey", "type": "TXT"},
    ]


def register_watches(settings):
    """Ask dnshelper to watch the mail records (idempotent; best effort)."""
    if not instance():
        return
    for zone, selector in sending_zones(settings).items():
        call("watch-records", {"zone": zone, "records": watched_records(selector)})


def health(zone=None):
    return call("get-zone-health", {} if zone is None else {"zone": zone})


def refresh():
    """Read the health results, save the relevant zones, warn on problems."""
    if not instance():
        return {}
    result = health()
    zones = sending_zones(load_settings())
    relevant = {}
    for entry in result.get("zones") or []:
        name = (entry.get("zone") or "").lower()
        if name not in zones:
            continue
        checks = {check: (info or {}).get("status")
                  for check, info in (entry.get("checks") or {}).items()}
        relevant[name] = {"status": entry.get("status"),
                          "changed": entry.get("changed"), "checks": checks}
        if entry.get("status") in ("failed", "warning"):
            print(agent.SD_WARNING
                  + f"DNS zone {name}: {entry['status']} - check dnshelper's zone health",
                  file=sys.stderr)
    status = {"node_dns": result.get("node_dns"),
              "checked": result.get("checked"),
              "zones": relevant}
    tmp = STATE_FILE + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(status, fp, indent=2, sort_keys=True)
        fp.write("\n")
    os.replace(tmp, STATE_FILE)
    return status


def status():
    try:
        with open(STATE_FILE, encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}
