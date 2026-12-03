# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Inbound store (kumomta_inbound.py), new rule fields, webhook endpoints,
# masked address helpers and the HTTPS API of the integrations for
# addresses, destinations, messages and webhooks (imageroot/bin/kumomta-api).
# No node and no Docker: kumomta-api runs on a local port in this process.

import base64
import copy
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "imageroot/pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock()}):
    import kumomta_ns8 as kumo
    import kumomta_inbound as inbound

RAW = (b"From: Alice <alice@sender.test>\r\nTo: <inbox@alias.test>\r\nSubject: Order 42\r\n"
       b"Authentication-Results: mx.test; spf=pass\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: multipart/mixed; boundary=XX\r\n\r\n"
       b"--XX\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nHello\r\n\r\nOn Monday Bob wrote:\r\n> old\r\n"
       b"--XX\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=\"invoice.pdf\"\r\n"
       b"Content-Transfer-Encoding: base64\r\n\r\n" + base64.b64encode(b"%PDF" + b"x" * 100) + b"\r\n--XX--\r\n")


class StateDir(unittest.TestCase):
    """Each test in its own state directory"""

    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix="kumomta-inbound-")
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.cwd)

    def settings(self, **extra):
        settings = copy.deepcopy(kumo.DEFAULTS)
        settings.update(copy.deepcopy(kumo.MANAGED_DEFAULTS))
        settings.update({"hostname": "mx.example.net", "srs_domain": "fwd.example.net"})
        settings.update(extra)
        return settings


class StoreTest(StateDir):
    def test_store_parse_and_owner_isolation(self):
        view = inbound.store_message(RAW, rule_id="r1", action="store", owner="p1", tenant="t",
                                     mail_from="a@sender.test", rcpt_to="inbox@alias.test")
        self.assertEqual((view["from"], view["subject"], view["attachments"]), ("alice@sender.test", "Order 42", 1))
        self.assertEqual(oct(os.stat(inbound.message_path(view["id"])).st_mode & 0o777), "0o600")
        self.assertIsNone(inbound.get_message(view["id"], owner="p2"))
        detail = inbound.message_detail(view["id"], 1024 * 1024, owner="p1")
        self.assertEqual(detail["text_reply_only"], "Hello")
        self.assertEqual(detail["authentication"], "mx.test; spf=pass")
        self.assertEqual(detail["attachments"][0]["filename"], "invoice.pdf")
        self.assertTrue(detail["attachments"][0]["stored"])
        name, ctype, data = inbound.attachment(view["id"], 0, 1024 * 1024)
        self.assertEqual((name, ctype, data[:4]), ("invoice.pdf", "application/pdf", b"%PDF"))
        # Over the attachment limit: listed, not served
        self.assertFalse(inbound.message_detail(view["id"], 10)["attachments"][0]["stored"])
        self.assertIsNone(inbound.attachment(view["id"], 0, 10))

    def test_paging_purge_and_delete(self):
        ids = [inbound.store_message(RAW, rule_id="r1")["id"] for _ in range(5)]
        page, total = inbound.list_messages(limit=2)
        self.assertEqual(total, 5)
        rest, _ = inbound.list_messages(limit=10, before=page[-1]["id"])
        self.assertEqual(len(rest), 3)
        self.assertEqual({v["id"] for v in page + rest}, set(ids))
        self.assertTrue(inbound.delete_message(ids[0]))
        self.assertFalse(inbound.delete_message(ids[0]))
        self.assertEqual(inbound.purge(1, now=time.time() + 2 * 86400), 4)
        self.assertEqual(inbound.list_messages()[1], 0)
        self.assertEqual(os.listdir(inbound.MESSAGES_DIR), [])

    def test_delivery_backoff_and_failure(self):
        message_id = inbound.store_message(RAW)["id"]
        delivery_id = inbound.create_delivery("webhook", message_id, webhook_id="w1")
        now = time.time()
        for attempt in range(len(inbound.BACKOFF)):
            inbound.record_attempt(delivery_id, False, 500, "boom", now)
            view = inbound.get_delivery(delivery_id)
            self.assertEqual((view["status"], view["attempts"]), ("pending", attempt + 1))
        inbound.record_attempt(delivery_id, False, 500, "boom", now)
        self.assertEqual(inbound.get_delivery(delivery_id)["status"], "failed")
        self.assertEqual(inbound.replay(delivery_id)["status"], "pending")
        inbound.record_attempt(delivery_id, True, 204)
        self.assertEqual(inbound.get_delivery(delivery_id)["status"], "delivered")
        self.assertEqual(inbound.last_webhook_status()["w1"][0], "delivered")

    def test_counters_and_reverse_aliases(self):
        self.assertEqual([inbound.hit("r1") for _ in range(3)], [1, 2, 3])
        token = inbound.reverse_alias("r1", "shop@alias.test", "Alice@Sender.test")
        self.assertEqual(inbound.reverse_alias("r1", "shop@alias.test", "alice@sender.test"), token)
        self.assertNotEqual(inbound.reverse_alias("r1", "shop@alias.test", "bob@sender.test"), token)
        self.assertEqual(inbound.lookup_reverse(token.upper())["contact"], "Alice@Sender.test")
        self.assertIsNone(inbound.lookup_reverse("../etc"))
        inbound.forget_rule("r1")
        self.assertIsNone(inbound.lookup_reverse(token))
        self.assertNotIn("r1", inbound.counters())

    def test_signature_matches_the_documented_scheme(self):
        body = b'{"a":1}'
        header = inbound.signature_header("secret", body, ts=1763280000)
        import hashlib
        import hmac
        expected = hmac.new(b"secret", b"1763280000." + body, hashlib.sha256).hexdigest()
        self.assertEqual(header, f"t=1763280000,v1={expected}")


class RuleFieldsTest(StateDir):
    def test_several_destinations_webhook_parsedmarc_and_masked(self):
        s = self.settings(domains=[{"domain": "alias.test", "selector": "k1", "owner": "", "tenant": ""}])
        d1, _ = kumo.add_destination(s, "a@dest.test")
        d2, _ = kumo.add_destination(s, "b@dest.test")
        rule = kumo.add_rule(s, {"domain": "alias.test", "local_part": "team", "action": "forward",
                                 "destinations": [d1["id"], d2["id"], d1["id"]]})
        self.assertEqual(rule["destinations"], [d1["id"], d2["id"]])
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_rule(s, {"domain": "alias.test", "local_part": "m", "action": "forward",
                              "destinations": [d1["id"]], "reply_through": True})
        self.assertEqual(ctx.exception.code, "reply_domain_required")
        s["reply_domain"] = "reply.test"
        masked = kumo.add_rule(s, {"domain": "alias.test", "local_part": "amazon", "generate": True,
                                   "action": "forward", "destinations": [d1["id"]], "reply_through": True,
                                   "max_messages": 5})
        self.assertRegex(masked["local_part"], r"^amazon\.[a-z2-9]{6}$")
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_rule(s, {"domain": "other.test", "local_part": "m", "action": "forward",
                              "destinations": [d1["id"]], "reply_through": True})
        self.assertEqual(ctx.exception.code, "alias_domain_not_sending")
        for data, code in [
            ({"action": "webhook", "webhook_id": "wx"}, "webhook_not_found"),
            ({"action": "parsedmarc"}, "parsedmarc_module_required"),
            ({"action": "store", "max_messages": -1}, "invalid_max_messages"),
        ]:
            with self.subTest(code=code), self.assertRaises(kumo.InboundError) as ctx:
                kumo.add_rule(s, dict({"domain": "alias.test", "local_part": "x"}, **data))
            self.assertEqual(ctx.exception.code, code)
        hook, secret = kumo.add_webhook(s, "https://app.example/hook")
        self.assertTrue(secret.startswith("whsec_"))
        self.assertEqual(kumo.read_secret(kumo.webhook_secret_name(hook["id"])), secret)
        stored = kumo.add_rule(s, {"domain": "alias.test", "local_part": "hook", "action": "webhook",
                                   "webhook_id": hook["id"]})
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.remove_webhook(s, hook["id"])
        self.assertEqual(ctx.exception.code, "webhook_in_use")
        self.assertNotIn("secret", json.dumps(kumo.webhook_view(s, hook)))
        data = kumo.inbound_policy_data(s)
        self.assertEqual(data["rule"][rule["id"]]["to"], [])   # not verified yet
        self.assertTrue(data["rule"][masked["id"]]["reply_through"])
        self.assertEqual(data["rule"][masked["id"]]["max_messages"], 5)
        self.assertEqual(data["rule"][stored["id"]]["action"], "webhook")
        self.assertEqual(data["reply_domain"], "reply.test")
        with self.assertRaises(kumo.InboundError):
            kumo.check_webhook_url("http://insecure.example/hook")

    def test_limit_reached_state_and_reset(self):
        s = self.settings()
        rule = kumo.add_rule(s, {"domain": "alias.test", "local_part": "a", "action": "store", "max_messages": 1})
        kumo.disable_rule(s, rule["id"], limit_reached=True)
        self.assertEqual(kumo.rule_state(s, rule), "limit_reached")
        self.assertNotIn(rule["id"], kumo.inbound_policy_data(s)["rule"])
        rule = kumo.update_rule(s, rule["id"], {"max_messages": 10})
        self.assertEqual(kumo.rule_state(s, rule), "active")

    def test_disable_token_and_reverse_entry(self):
        s = self.settings(reply_domain="reply.test", api_host="mta-api.example.net",
                          domains=[{"domain": "alias.test", "selector": "k1", "owner": "", "tenant": ""}])
        dest, _ = kumo.add_destination(s, "me@dest.test")
        kumo.confirm_destination(s, dest["id"])
        rule = kumo.add_rule(s, {"domain": "alias.test", "local_part": "shop", "action": "forward",
                                 "destinations": [dest["id"]], "reply_through": True})
        token = kumo.alias_disable_token(rule["id"])
        self.assertEqual(kumo.check_alias_disable_token(token), rule["id"])
        self.assertIsNone(kumo.check_alias_disable_token(token[:-1] + ("a" if token[-1] != "a" else "b")))
        self.assertTrue(kumo.alias_disable_url(s, rule["id"]).startswith("https://mta-api.example.net/api/v1/alias/"))
        entry = kumo.reverse_entry(s, {"token": "t", "rule_id": rule["id"], "alias": "shop@alias.test",
                                       "contact": "c@x.test"})
        self.assertEqual((entry["destinations"], entry["enabled"]), (["me@dest.test"], True))
        kumo.disable_rule(s, rule["id"])
        self.assertFalse(kumo.reverse_entry(s, {"token": "t", "rule_id": rule["id"], "alias": "a",
                                                "contact": "c"})["enabled"])


class ReportsTest(StateDir):
    def test_report_addresses_in_the_dns_records(self):
        s = self.settings(dmarc_reports_address="dmarc@reports.example.net",
                          tls_reports_address="tls@reports.example.net")
        dom = {"domain": "customer.test", "selector": "k1"}
        with patch.object(kumo, "dkim_record", return_value=None):
            records = {r["check"]: r for r in kumo.domain_records(s, dom)}
        self.assertEqual(records["dmarc"]["value"], "v=DMARC1; p=none; rua=mailto:dmarc@reports.example.net")
        self.assertEqual(records["dmarc_report_auth"]["name"], "customer.test._report._dmarc.reports.example.net")
        self.assertEqual(records["tls_rpt"], dict(records["tls_rpt"], name="_smtp._tls.customer.test",
                                                  value="v=TLSRPTv1; rua=mailto:tls@reports.example.net"))
        s = self.settings()
        with patch.object(kumo, "dkim_record", return_value=None):
            records = {r["check"]: r for r in kumo.domain_records(s, dom)}
        self.assertEqual(records["dmarc"]["value"], "v=DMARC1; p=none; rua=mailto:dmarc@customer.test")
        self.assertNotIn("tls_rpt", records)
        self.assertNotIn("dmarc_report_auth", records)

    def test_domains_event_is_published_on_change_only(self):
        s = self.settings(parsedmarc_module="parsedmarc1",
                          domains=[{"domain": "a.test", "selector": "k1", "tenant": "Acme"}],
                          inbound_rules=[{"id": "r1", "domain": "alias.test", "tenant": "beta", "match": "exact",
                                          "local_part": "x", "action": "store"}])
        data = kumo.domains_event_data(s)
        self.assertEqual(data["parsedmarc_module"], "parsedmarc1")
        self.assertEqual(data["domains"], [
            {"domain": "a.test", "tenant": "Acme", "sending": True, "inbound": False},
            {"domain": "alias.test", "tenant": "beta", "sending": False, "inbound": True}])
        published = []
        rdb = MagicMock()
        rdb.__enter__.return_value.publish.side_effect = lambda channel, body: published.append((channel, body))
        with patch.object(kumo.agent, "redis_connect", return_value=rdb), \
                patch.dict(os.environ, {"AGENT_ID": "module/kumomta1"}):
            self.assertTrue(kumo.publish_domains_changed(s))
            self.assertFalse(kumo.publish_domains_changed(s))
            s["domains"][0]["tenant"] = "Other"
            self.assertTrue(kumo.publish_domains_changed(s))
        self.assertEqual([c for c, _ in published], ["module/kumomta1/event/kumomta-domains-changed"] * 2)


class ApiTest(StateDir):
    """The integration endpoints over HTTP"""

    def setUp(self):
        super().setUp()
        settings = self.settings(
            api_host="mta-api.example.net",
            domains=[{"domain": "p1.test", "selector": "k1", "owner": "p1", "tenant": ""},
                     {"domain": "p2.test", "selector": "k1", "owner": "p2", "tenant": ""}],
            integrations=[
                {"name": "p1", "tenant": "", "tenant_prefix": "", "max_addresses": 2, "max_destinations": 0,
                 "scopes": ["aliases", "messages", "inbound"]},
                {"name": "p2", "tenant": "", "tenant_prefix": "", "scopes": ["domains"]},
            ])
        kumo.save_settings(settings)
        self.password = "p" * 20
        patches = [patch.object(kumo, "check_integration_password", side_effect=lambda n, p: p == self.password),
                   patch.object(kumo, "apply_policy"),
                   patch.object(kumo, "send_confirmation", return_value=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with patch.dict(sys.modules, {"kumomta_ns8": kumo, "kumomta_inbound": inbound}):
            module = runpy.run_path(str(ROOT / "imageroot/bin/kumomta-api"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), module["Handler"])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, user="p1", raw=False):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{self.password}".encode()).decode())
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = response.read()
                return response.status, (payload if raw else json.loads(payload))
        except urllib.error.HTTPError as ex:
            return ex.code, json.loads(ex.read())

    def test_scopes(self):
        self.assertEqual(self.call("GET", "/api/v1/addresses", user="p2")[0], 403)
        self.assertEqual(self.call("GET", "/api/v1/domains")[0], 403)
        status, who = self.call("GET", "/api/v1/whoami")
        self.assertEqual((status, who["max_addresses"]), (200, 2))

    def test_addresses_destinations_quota_and_ownership(self):
        status, dest = self.call("POST", "/api/v1/destinations", {"address": "me@dest.test"})
        self.assertEqual((status, dest["status"], dest["confirmation_sent"]), (201, "pending", True))
        status, err = self.call("POST", "/api/v1/addresses", {"domain": "p2.test", "local_part": "x",
                                                              "action": "store"})
        self.assertEqual((status, err["error"]), (403, "domain_not_allowed"))
        status, rule = self.call("POST", "/api/v1/addresses", {"domain": "p1.test", "local_part": "team",
                                                               "action": "forward",
                                                               "destinations": [dest["id"]]})
        self.assertEqual((status, rule["owner"], rule["state"]), (201, "p1", "unverified"))
        status, _ = self.call("POST", "/api/v1/addresses", {"domain": "p1.test", "local_part": "two",
                                                            "action": "store"})
        self.assertEqual(status, 201)
        status, err = self.call("POST", "/api/v1/addresses", {"domain": "p1.test", "local_part": "three",
                                                              "action": "store"})
        self.assertEqual((status, err["error"]), (403, "address_quota"))
        status, rule = self.call("PATCH", f"/api/v1/addresses/{rule['id']}", {"enabled": False, "owner": "p2"})
        self.assertEqual((status, rule["state"], rule["owner"]), (200, "disabled", "p1"))
        status, err = self.call("DELETE", f"/api/v1/destinations/{dest['id']}")
        self.assertEqual((status, err["error"]), (409, "destination_in_use"))
        self.assertEqual(self.call("DELETE", f"/api/v1/addresses/{rule['id']}")[0], 200)
        self.assertEqual(self.call("DELETE", f"/api/v1/destinations/{dest['id']}")[0], 200)

    def test_messages_are_scoped_to_their_owner(self):
        mine = inbound.store_message(RAW, rule_id="r1", owner="p1")
        inbound.store_message(RAW, rule_id="r2", owner="p2")
        status, listing = self.call("GET", "/api/v1/messages?limit=10")
        self.assertEqual((status, listing["total"], listing["messages"][0]["id"]), (200, 1, mine["id"]))
        status, detail = self.call("GET", f"/api/v1/messages/{mine['id']}")
        self.assertEqual(detail["subject"], "Order 42")
        status, raw = self.call("GET", f"/api/v1/messages/{mine['id']}/raw", raw=True)
        self.assertEqual(raw, RAW)
        status, data = self.call("GET", f"/api/v1/messages/{mine['id']}/attachments/0", raw=True)
        self.assertEqual((status, data[:4]), (200, b"%PDF"))
        other = inbound.list_messages(owner="p2")[0][0]
        self.assertEqual(self.call("GET", f"/api/v1/messages/{other['id']}")[0], 404)
        self.assertEqual(self.call("DELETE", f"/api/v1/messages/{mine['id']}")[0], 200)

    def test_webhooks(self):
        status, hook = self.call("POST", "/api/v1/webhooks", {"url": "https://app.p1.test/hook"})
        self.assertEqual(status, 201)
        self.assertTrue(hook["secret"].startswith("whsec_"))
        status, listing = self.call("GET", "/api/v1/webhooks")
        self.assertNotIn("secret", json.dumps(listing))
        status, rotated = self.call("PATCH", f"/api/v1/webhooks/{hook['id']}", {"rotate_secret": True})
        self.assertNotEqual(rotated["secret"], hook["secret"])
        status, err = self.call("POST", "/api/v1/webhooks", {"url": "http://plain.test/x"})
        self.assertEqual((status, err["error"]), (422, "invalid_url"))
        message_id = inbound.store_message(RAW, owner="p1")["id"]
        delivery = inbound.create_delivery("webhook", message_id, owner="p1", webhook_id=hook["id"])
        status, deliveries = self.call("GET", f"/api/v1/webhooks/{hook['id']}/deliveries")
        self.assertEqual(deliveries["deliveries"][0]["id"], delivery)
        self.assertEqual(self.call("POST", f"/api/v1/webhooks/deliveries/{delivery}/replay")[0], 200)
        self.assertEqual(self.call("DELETE", f"/api/v1/webhooks/{hook['id']}")[0], 200)

    def test_internal_endpoints_refuse_proxied_requests(self):
        kumo.ensure_internal_token()
        request = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/internal/hit",
                                         data=b"{}", method="POST")
        request.add_header("X-NS8-Internal-Token", kumo.read_secret(kumo.INTERNAL_TOKEN))
        request.add_header("X-Forwarded-For", "203.0.113.5")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
