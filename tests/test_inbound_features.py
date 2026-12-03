# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Several destinations per rule, the inbound store (store, webhook and
# parsedmarc rules), message limits and masked addresses with reply-through,
# in the real policy: kumod of the pinned image (tests/kumod_bench.py) with
# kumomta-api running in this process, an SMTP sink for every delivery and
# a local HTTP receiver for the webhook events. Skipped without Docker.
#
#   python3 -m unittest tests.test_inbound_features -v

from email import message_from_string
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import sys
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kumod_bench import Bench, docker_available, free_port, inbound, kumo, message  # noqa: E402

KEY = "s" * 48
SRS = "fwd.bench.test"
REPLY = "reply.bench.test"
MASKED = "masked.bench.test"
HOOK_SECRET = "whsec_bench_secret"

# sender.test: SPF allows the test client; dest.test: the provider of the
# destinations, SPF allows the test client too (the replies come from it)
ZONES = [
    """$ORIGIN sender.test.
@ 300 IN TXT "v=spf1 ip4:127.0.0.1 -all"
_dmarc 300 IN TXT "v=DMARC1; p=none"
""",
    """$ORIGIN dest.test.
@ 300 IN TXT "v=spf1 ip4:127.0.0.1 -all"
""",
    """$ORIGIN other.test.
@ 300 IN TXT "v=spf1 -all"
""",
]


def rule(rid, domain, local_part, action, match="exact", **extra):
    entry = {"id": rid, "domain": domain, "match": match, "local_part": local_part, "action": action,
             "destinations": [], "enabled": True, "expires_at": "", "label": "", "owner": "", "tenant": "",
             "webhook_id": "", "max_messages": 0, "reply_through": False}
    entry.update(extra)
    return entry


class HookReceiver(ThreadingHTTPServer):
    """Records the webhook requests; answers fail_with while it is set"""

    def __init__(self):
        self.requests = []
        self.fail_with = 0

        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                receiver.requests.append({"headers": {k.lower(): v for k, v in self.headers.items()},
                                          "body": body})
                self.send_response(receiver.fail_with or 204)
                self.end_headers()

        super().__init__(("127.0.0.1", free_port()), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


@unittest.skipUnless(docker_available(), "Docker is not available")
class InboundFeaturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hooks = HookReceiver()
        bench = Bench(dns_zones=ZONES, api=True)
        bench.settings.update({
            "srs_domain": SRS,
            "reply_domain": REPLY,
            "api_host": "mta-api.bench.test",
            "parsedmarc_module": "parsedmarc1",
            "domains": [{"domain": d, "selector": "kumo1", "owner": "", "tenant": "", "status": "verified"}
                        for d in (SRS, REPLY, MASKED)],
            "forward_destinations": [
                {"id": "d1", "address": "me@dest.test", "status": "verified", "owner": ""},
                {"id": "d2", "address": "partner@dest.test", "status": "verified", "owner": ""},
                {"id": "d3", "address": "later@dest.test", "status": "pending", "owner": ""},
            ],
            "inbound_webhooks": [{"id": "w1", "url": f"http://127.0.0.1:{cls.hooks.server_port}/hook",
                                  "owner": "", "description": "", "enabled": True, "created": ""}],
            "inbound_rules": [
                rule("r0000000000a1", "alias.test", "team", "forward", destinations=["d1", "d2", "d3"]),
                rule("r0000000000a2", "alias.test", "inbox", "store", tenant="t9"),
                rule("r0000000000a3", "alias.test", "support", "webhook", webhook_id="w1"),
                rule("r0000000000a4", "alias.test", "dmarc", "parsedmarc"),
                rule("r0000000000a5", "alias.test", "limited", "forward", destinations=["d1"], max_messages=2),
                rule("r0000000000a6", MASKED, "shop.k7q2m9", "forward", destinations=["d1", "d2"],
                     reply_through=True),
            ],
        })
        bench.extra_secrets["srs_key"] = KEY
        bench.extra_secrets["inbound_webhook_w1"] = HOOK_SECRET
        for domain in (SRS, REPLY, MASKED):
            bench.add_dkim_key(domain, "kumo1")
        cls.bench = bench.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.bench.__exit__(None, None, None)
        cls.hooks.shutdown()
        cls.hooks.server_close()

    # -- helpers ------------------------------------------------------------

    def send(self, rcpt, sender="someone@sender.test", subject=None, extra_headers="", from_header=None):
        subject = subject or f"t-{time.time_ns()}"
        result = self.bench.send(sender, [rcpt], message(from_header or sender, rcpt, subject,
                                                         extra_headers=extra_headers))
        return subject, result

    def copies(self, subject, count, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            found = [m for m in list(self.bench.sink.messages) if f"Subject: {subject}\r\n" in m["data"]]
            if len(found) >= count:
                time.sleep(0.5)
                return [m for m in list(self.bench.sink.messages) if f"Subject: {subject}\r\n" in m["data"]]
            time.sleep(0.2)
        return [m for m in list(self.bench.sink.messages) if f"Subject: {subject}\r\n" in m["data"]]

    def stored(self, subject, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            views, _ = inbound.list_messages(limit=500)
            for view in views:
                if view["subject"] == subject:
                    return view
            time.sleep(0.3)
        return None

    def worker_pass(self, sent=None):
        """One pass of the delivery worker of kumomta-api"""
        reports = sent if sent is not None else []

        def send_report(module, raw):
            reports.append((module, raw))
            return True, ""
        return inbound.process_deliveries(kumo.load_settings(), kumo.read_secret, send_report)

    # -- several destinations -----------------------------------------------

    def test_one_copy_per_verified_destination(self):
        subject, result = self.send("team@alias.test")
        self.assertEqual(result["DATA"][0], 250, result)
        copies = self.copies(subject, 2)
        self.assertEqual(sorted(r for m in copies for r in m["recipients"]),
                         ["me@dest.test", "partner@dest.test"], self.bench.logs()[-3000:])
        for m in copies:
            self.assertEqual(m["sender"].rpartition("@")[2], SRS)
            self.assertEqual(kumo.srs_decode(KEY, m["sender"].rpartition("@")[0]), "someone@sender.test")
            headers = message_from_string(m["data"])
            self.assertEqual(headers["From"], "<someone@sender.test>")
            self.assertEqual(headers["X-NS8-Forwarded"], "mx.bench.test")

    # -- inbound store ---------------------------------------------------------

    def test_store_rule_keeps_the_message(self):
        subject, result = self.send("inbox@alias.test",
                                    extra_headers="Content-Type: text/plain; charset=utf-8\r\n")
        self.assertEqual(result["DATA"][0], 250, result)
        view = self.stored(subject)
        self.assertIsNotNone(view, self.bench.logs()[-3000:])
        self.assertEqual((view["rule_id"], view["action"], view["tenant"]), ("r0000000000a2", "store", "t9"))
        self.assertEqual((view["mail_from"], view["rcpt_to"]), ("someone@sender.test", "inbox@alias.test"))
        detail = inbound.message_detail(view["id"], 10 * 1024 * 1024)
        self.assertIn("Hello", detail["text"])
        self.assertIn("spf=pass", detail["authentication"])
        self.assertEqual(self.copies(subject, 1, timeout=2), [])

    def test_webhook_rule_posts_a_signed_event_and_retries(self):
        self.hooks.fail_with = 503
        subject, result = self.send("support@alias.test")
        self.assertEqual(result["DATA"][0], 250, result)
        view = self.stored(subject)
        self.assertIsNotNone(view, self.bench.logs()[-3000:])
        delivery = inbound.list_deliveries(webhook_id="w1")[0]
        self.assertEqual((delivery["message_id"], delivery["status"]), (view["id"], "pending"))
        self.worker_pass()
        delivery = inbound.get_delivery(delivery["id"])
        self.assertEqual((delivery["status"], delivery["attempts"], delivery["last_code"]), ("pending", 1, 503))
        # Replay: delivered at once now that the receiver answers
        self.hooks.fail_with = 0
        inbound.replay(delivery["id"])
        self.worker_pass()
        self.assertEqual(inbound.get_delivery(delivery["id"])["status"], "delivered")
        request = self.hooks.requests[-1]
        payload = json.loads(request["body"])
        self.assertEqual(payload["type"], "inbound.received")
        self.assertEqual(payload["data"]["message_id"], view["id"])
        self.assertEqual(payload["data"]["subject"], subject)
        self.assertEqual(payload["data"]["rule_id"], "r0000000000a3")
        ts = request["headers"]["x-kumomta-signature"].split(",")[0][2:]
        self.assertEqual(request["headers"]["x-kumomta-signature"],
                         inbound.signature_header(HOOK_SECRET, request["body"], ts))

    def test_parsedmarc_rule_hands_the_report_over(self):
        subject, result = self.send("dmarc@alias.test")
        self.assertEqual(result["DATA"][0], 250, result)
        view = self.stored(subject)
        self.assertIsNotNone(view)
        sent = []
        self.worker_pass(sent)
        self.assertEqual([m for m, _ in sent], ["parsedmarc1"])
        self.assertIn(f"Subject: {subject}".encode(), sent[0][1])
        deliveries = [d for d in inbound.list_deliveries(target="parsedmarc") if d["message_id"] == view["id"]]
        self.assertEqual(deliveries[0]["status"], "delivered")

    # -- message limit ----------------------------------------------------------

    def test_max_messages_disables_the_address(self):
        for _ in range(2):
            _, result = self.send("limited@alias.test")
            self.assertEqual(result["DATA"][0], 250, result)
        rule = kumo.find_rule(kumo.load_settings(), "r0000000000a5")
        self.assertTrue(rule["limit_reached"])
        self.assertEqual(inbound.counters()["r0000000000a5"][0], 2)
        # The policy reload refuses the third
        end = time.time() + 15
        while time.time() < end:
            _, result = self.send("limited@alias.test")
            if result["limited@alias.test"][0] == 550:
                break
            time.sleep(1)
        self.assertEqual(result["limited@alias.test"][0], 550, result)

    # -- masked addresses ---------------------------------------------------------

    def masked_copy(self, sender="alice@sender.test", extra=""):
        subject, result = self.send(f"shop.k7q2m9@{MASKED}", sender=sender,
                                    extra_headers=f"From: Alice <{sender}>\r\n{extra}")
        self.assertEqual(result["DATA"][0], 250, result)
        copies = self.copies(subject, 2)
        self.assertEqual(len(copies), 2, self.bench.logs()[-3000:])
        return subject, copies

    def test_masked_forward_hides_the_destination_and_offers_disable(self):
        _, copies = self.masked_copy()
        froms = set()
        for m in copies:
            headers = message_from_string(m["data"])
            froms.add(headers["From"])
            self.assertEqual(headers["X-NS8-Alias"], f"shop.k7q2m9@{MASKED}")
            self.assertTrue(headers["List-Unsubscribe"].startswith("<https://mta-api.bench.test/api/v1/alias/"))
            self.assertEqual(headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
            self.assertIn(f"d={REPLY}", headers["DKIM-Signature"])
            self.assertIsNone(headers["Reply-To"])
        self.assertEqual(len(froms), 1)
        sender = froms.pop()
        self.assertIn("alice at sender.test", sender)
        token = sender.rpartition("<")[2].split("@")[0]
        entry = inbound.lookup_reverse(token)
        self.assertEqual((entry["contact"], entry["alias"]), ("alice@sender.test", f"shop.k7q2m9@{MASKED}"))
        # The same contact keeps its reverse alias
        _, again = self.masked_copy()
        self.assertEqual(message_from_string(again[0]["data"])["From"].rpartition("<")[2].split("@")[0], token)

    def reverse_token(self):
        _, copies = self.masked_copy(sender="bob@sender.test")
        return message_from_string(copies[0]["data"])["From"].rpartition("<")[2].split("@")[0]

    def test_reply_through_leaves_from_the_masked_address(self):
        token = self.reverse_token()
        subject = f"t-{time.time_ns()}"
        body = (f"From: Me <me@dest.test>\r\nTo: <{token}@{REPLY}>\r\nSubject: {subject}\r\n"
                f"X-Gm-Message-State: secret-provider-data\r\nMessage-ID: <abc@mail.dest.test>\r\n"
                f"Received: from laptop.home (10.1.2.3)\r\n\r\nThanks!\r\n")
        result = self.bench.send("me@dest.test", [f"{token}@{REPLY}"], body)
        self.assertEqual(result["DATA"][0], 250, (result, self.bench.logs()[-3000:]))
        m = self.copies(subject, 1)
        self.assertEqual(len(m), 1, self.bench.logs()[-3000:])
        m = m[0]
        self.assertEqual(m["recipients"], ["bob@sender.test"])
        local, _, domain = m["sender"].rpartition("@")
        self.assertEqual((domain, kumo.srs_decode(KEY, local)), (SRS, f"shop.k7q2m9@{MASKED}"))
        headers = message_from_string(m["data"])
        self.assertEqual(headers["From"], f"<shop.k7q2m9@{MASKED}>")
        self.assertEqual(headers["To"], "<bob@sender.test>")
        self.assertIn(f"d={MASKED}", headers["DKIM-Signature"])
        for leak in ("me@dest.test", "dest.test", "X-Gm-Message-State", "10.1.2.3", "laptop.home"):
            self.assertNotIn(leak, m["data"])

    def test_reply_from_someone_else_is_refused(self):
        token = self.reverse_token()
        # Not a destination of the masked address
        body = f"From: <x@other.test>\r\nTo: <{token}@{REPLY}>\r\nSubject: s\r\n\r\nx\r\n"
        result = self.bench.send("x@other.test", [f"{token}@{REPLY}"], body)
        self.assertEqual(result["DATA"][0], 550)
        self.assertIn("owner", result["DATA"][1])
        # A forged destination address that fails SPF (from another network
        # than dest.test allows is not testable from 127.0.0.1): a wrong
        # From header with the right envelope is refused too
        body = f"From: <intruder@sender.test>\r\nTo: <{token}@{REPLY}>\r\nSubject: s\r\n\r\nx\r\n"
        result = self.bench.send("me@dest.test", [f"{token}@{REPLY}"], body)
        self.assertEqual(result["DATA"][0], 550)

    def test_unknown_reverse_alias_is_refused_at_rcpt(self):
        result = self.bench.send("me@dest.test", [f"zzzzzzzzzzzzzzzz@{REPLY}"],
                                 f"From: <me@dest.test>\r\nSubject: s\r\n\r\nx\r\n")
        self.assertEqual(result[f"zzzzzzzzzzzzzzzz@{REPLY}"][0], 550)

    def test_disable_link_post_disables_the_address(self):
        token = kumo.alias_disable_token("r0000000000a6")
        url = f"http://127.0.0.1:{self.bench.api_port}/api/v1/alias/{token}"
        with urllib.request.urlopen(url, timeout=10) as response:
            self.assertIn(b"Disable the address", response.read())
        self.assertTrue(kumo.find_rule(kumo.load_settings(), "r0000000000a6")["enabled"])
        request = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
            self.assertFalse(kumo.find_rule(kumo.load_settings(), "r0000000000a6")["enabled"])
            end = time.time() + 15
            while time.time() < end:
                _, result = self.send(f"shop.k7q2m9@{MASKED}")
                if result[f"shop.k7q2m9@{MASKED}"][0] == 550:
                    break
                time.sleep(1)
            self.assertEqual(result[f"shop.k7q2m9@{MASKED}"][0], 550)
        finally:
            with kumo.settings_lock():
                settings = kumo.load_settings()
                kumo.find_rule(settings, "r0000000000a6")["enabled"] = True
                kumo.save_settings(settings)
            self.bench.bump_epoch()

    def test_internal_endpoints_need_the_token(self):
        request = urllib.request.Request(f"http://127.0.0.1:{self.bench.api_port}/internal/hit",
                                         data=b'{"rule_id": "r0000000000a2"}', method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(ctx.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
