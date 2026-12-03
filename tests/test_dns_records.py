#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

"""DNS records of the sending domains through ns8-dnshelper
(bin/publish-dns-records, pypkg/maildns.py)"""

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1] / "imageroot"
sys.path.insert(0, str(ROOT / "pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock(), "agent.tasks": MagicMock()}):
    import kumomta_ns8 as kumo
    import maildns
    loader = importlib.machinery.SourceFileLoader("publish_dns_records", str(ROOT / "bin" / "publish-dns-records"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    pdr = importlib.util.module_from_spec(spec)
    loader.exec_module(pdr)


def settings():
    s = dict(kumo.DEFAULTS)
    s.update({"hostname": "mta.example.net", "bounce_domain": "bounce.example.net",
              "dmarc_reports_address": "dmarc@reports.example.net", "tls_reports_address": "tls@reports.example.net",
              "spf_include": "", "domains": [{"domain": "example.org", "selector": "kumo1", "tenant": "acme"}]})
    return s


class DnsRecordsTest(unittest.TestCase):
    def test_records_and_policies(self):
        with patch.object(kumo, "dkim_record", return_value={"name": "kumo1._domainkey.example.org", "type": "TXT",
                                                             "value": "v=DKIM1; k=rsa; p=AAAA"}):
            domains = pdr.records_of(settings())
        records = {r["check"]: r for r in domains[0]["records"]}
        self.assertEqual(domains[0]["tenant"], "acme")
        self.assertEqual(records["dkim"]["policy"], "replace")
        self.assertEqual(records["spf"]["policy"], "create")
        self.assertEqual(records["return_path"]["value"], "bounce.example.net")
        self.assertIn("tls_rpt", records)
        # In the zone of the report domain: left to ns8-parsedmarc
        self.assertNotIn("dmarc_report_auth", records)

    def test_publish_plan(self):
        with patch.object(kumo, "dkim_record", return_value=None):
            domains = pdr.records_of(settings())
        existing = [{"name": "@", "type": "TXT", "data": "v=spf1 include:_spf.google.com ~all"}]
        remove, add, results = maildns.plan_zone("example.org", domains[0]["records"], existing)
        status = {r["check"]: r["status"] for r in results}
        self.assertEqual(status["spf"], "differs")
        self.assertEqual(remove, [])
        self.assertIn({"name": "bounces", "type": "CNAME", "data": "bounce.example.net."}, add)

    def test_attach_dns_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dns-records.json")
            with open(path, "w") as fp:
                json.dump({"domains": {"example.org": {"zone": "example.org", "status": "in_sync"}}}, fp)
            views = kumo.attach_dns_state([{"domain": "example.org"}, {"domain": "other.example"}], path)
        self.assertEqual(views[0]["dns"]["status"], "in_sync")
        self.assertNotIn("dns", views[1])


if __name__ == "__main__":
    unittest.main()
