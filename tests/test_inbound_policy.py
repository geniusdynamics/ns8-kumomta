# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Inbound rules, forwarding and SRS in the real policy: kumod of the pinned
# image runs the rendered init.lua (tests/kumod_bench.py), and an SMTP sink
# receives every delivery. Skipped without Docker.
#
#   python3 -m unittest tests.test_inbound_policy -v

from email import message_from_string
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kumod_bench import Bench, docker_available, kumo, message  # noqa: E402

KEY = "s" * 48
SRS = "fwd.bench.test"


# DNS of the test domains, served by a KumoMTA Test resolver (no real DNS):
# - sender.test: SPF allows the test client (127.0.0.1), DMARC p=reject
# - strict.test: DMARC p=reject, no SPF: mail claiming it fails DMARC
# - relaxed.test: DMARC p=none
ZONES = [
    """$ORIGIN sender.test.
@ 300 IN TXT "v=spf1 ip4:127.0.0.1 -all"
_dmarc 300 IN TXT "v=DMARC1; p=reject"
""",
    """$ORIGIN strict.test.
_dmarc 300 IN TXT "v=DMARC1; p=reject; rua=mailto:dmarc@strict.test"
""",
    """$ORIGIN relaxed.test.
_dmarc 300 IN TXT "v=DMARC1; p=none"
""",
]


def rule(rid, domain, local_part, action, match="exact", **extra):
    entry = {"id": rid, "domain": domain, "match": match, "local_part": local_part, "action": action,
             "destinations": [], "enabled": True, "expires_at": "", "label": "", "owner": "", "tenant": ""}
    entry.update(extra)
    return entry


@unittest.skipUnless(docker_available(), "Docker is not available")
class InboundPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bench = Bench(dns_zones=ZONES)
        settings = {
            "srs_domain": SRS,
            "domains": [{"domain": SRS, "selector": "kumo1", "owner": "", "tenant": "", "status": "verified"}],
            "forward_arc_domain": SRS,
            "inbound_routes": [{"domain": "internal.test", "host": bench.sink_host, "port": bench.sink_port}],
            "forward_destinations": [
                {"id": "d1", "address": "me@dest.test", "status": "verified", "owner": ""},
                {"id": "d2", "address": "later@dest.test", "status": "pending", "owner": ""},
            ],
            "inbound_rules": [
                rule("r-hello", "alias.test", "hello", "forward", destinations=["d1"], tenant="t1"),
                rule("r-new", "alias.test", "new", "forward", destinations=["d2"]),
                rule("r-sales", "alias.test", "sales-", "forward", match="prefix", destinations=["d1"]),
                rule("r-bill", "alias.test", "-billing", "forward", match="suffix", destinations=["d1"]),
                rule("r-gone", "alias.test", "gone", "reject"),
                rule("r-spam", "alias.test", "spam", "drop"),
                rule("r-old", "alias.test", "old", "forward", destinations=["d1"],
                     expires_at="2020-01-01T00:00:00Z"),
                rule("r-off", "alias.test", "off", "forward", destinations=["d1"], enabled=False),
                # A domain whose only rule is disabled: still owned (5.1.1),
                # never relayed (5.7.1 relaying not permitted)
                rule("r-offonly", "offonly.test", "only", "reject", enabled=False),
                rule("r-any", "catch.test", "", "forward", match="catch_all", destinations=["d1"]),
                rule("r-relay", "internal.test", "", "relay", match="catch_all"),
            ],
        }
        bench.settings.update(settings)
        bench.extra_secrets["srs_key"] = KEY
        bench.add_dkim_key(SRS, "kumo1")
        cls.bench = bench.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.bench.__exit__(None, None, None)

    # -- helpers ------------------------------------------------------------

    def send(self, rcpt, sender="someone@sender.test", subject=None, extra_headers="", recipients=None):
        subject = subject or f"t-{time.time_ns()}"
        result = self.bench.send(sender, recipients or [rcpt],
                                 message(sender or "nobody@sender.test", rcpt, subject, extra_headers=extra_headers))
        return subject, result

    def delivered(self, subject, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            for m in list(self.bench.sink.messages):
                if f"Subject: {subject}\r\n" in m["data"]:
                    return m
            time.sleep(0.2)
        return None

    def not_delivered(self, subject, wait=5):
        time.sleep(wait)
        return self.delivered(subject, timeout=0.1) is None

    # -- forwarding -----------------------------------------------------------

    def test_exact_rule_forwards_with_srs_and_arc(self):
        subject, result = self.send("hello@alias.test")
        self.assertEqual(result["hello@alias.test"][0], 250)
        self.assertEqual(result["DATA"][0], 250)
        m = self.delivered(subject)
        self.assertIsNotNone(m, self.bench.logs()[-3000:])
        self.assertEqual(m["recipients"], ["me@dest.test"])
        local, _, domain = m["sender"].rpartition("@")
        self.assertEqual(domain, SRS)
        self.assertEqual(kumo.srs_decode(KEY, local), "someone@sender.test")
        headers = message_from_string(m["data"])
        self.assertEqual(headers["X-NS8-Forwarded"], "mx.bench.test")
        self.assertIn("dmarc=", headers["Authentication-Results"])
        self.assertIn("spf=", headers["Authentication-Results"])
        # The original headers are kept
        self.assertEqual(headers["To"], "<hello@alias.test>")
        self.assertEqual(headers["From"], "<someone@sender.test>")
        # ARC set of this hop, signed with the key of the SRS domain
        self.assertIn("i=1", headers["ARC-Seal"])
        self.assertIn(f"d={SRS}", headers["ARC-Seal"])
        self.assertIsNotNone(headers["ARC-Message-Signature"])
        self.assertIsNotNone(headers["ARC-Authentication-Results"])

    def test_matching_order(self):
        for rcpt in ("hello+shop@alias.test", "sales-kenya@alias.test", "acme-billing@alias.test",
                     "whatever@catch.test"):
            with self.subTest(rcpt=rcpt):
                subject, result = self.send(rcpt)
                self.assertEqual(result[rcpt][0], 250)
                m = self.delivered(subject)
                self.assertIsNotNone(m)
                self.assertEqual(m["recipients"], ["me@dest.test"])

    def test_unknown_disabled_expired_and_rejected_addresses(self):
        for rcpt in ("nobody@alias.test", "gone@alias.test", "old@alias.test", "off@alias.test",
                     "only@offonly.test"):
            with self.subTest(rcpt=rcpt):
                _, result = self.send(rcpt)
                self.assertEqual(result[rcpt][0], 550)
                self.assertIn("5.1.1", result[rcpt][1])

    def test_unverified_destination_is_a_temporary_failure(self):
        _, result = self.send("new@alias.test")
        self.assertEqual(result["new@alias.test"][0], 450)

    def test_drop_accepts_and_discards(self):
        subject, result = self.send("spam@alias.test")
        self.assertEqual(result["DATA"][0], 250)
        self.assertTrue(self.not_delivered(subject))

    def test_relay_to_the_inbound_route(self):
        subject, result = self.send("anyone@internal.test")
        self.assertEqual(result["DATA"][0], 250)
        m = self.delivered(subject)
        self.assertIsNotNone(m)
        self.assertEqual((m["recipients"], m["sender"]), (["anyone@internal.test"], "someone@sender.test"))
        self.assertIn("Authentication-Results:", m["data"])

    def test_null_sender_is_forwarded_from_the_srs_domain(self):
        # A delivery status notification: null envelope sender, From the
        # reporting server's own domain
        subject = f"t-{time.time_ns()}"
        result = self.bench.send("", ["hello@alias.test"],
                                 message("mailer-daemon@relaxed.test", "hello@alias.test", subject))
        self.assertEqual(result["DATA"][0], 250)
        m = self.delivered(subject)
        self.assertIsNotNone(m)
        self.assertEqual(m["sender"], f"mailer-daemon@{SRS}")

    def test_two_aliases_in_one_transaction(self):
        subject = f"t-{time.time_ns()}"
        result = self.bench.send("someone@sender.test", ["hello@alias.test", "nobody@alias.test",
                                                         "sales-a@alias.test"],
                                 message("someone@sender.test", "hello@alias.test", subject))
        self.assertEqual(result["nobody@alias.test"][0], 550)
        self.assertEqual(result["DATA"][0], 250)
        time.sleep(3)
        copies = [m for m in self.bench.sink.messages if f"Subject: {subject}\r\n" in m["data"]]
        # Both aliases forward to me@dest.test: one copy, not one per alias
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0]["recipients"], ["me@dest.test"])

    # -- SRS addresses --------------------------------------------------------

    def test_bounce_to_an_srs_address_returns_to_the_original_sender(self):
        srs = kumo.srs_encode(KEY, "original@sender.test", SRS)
        subject = f"t-{time.time_ns()}"
        result = self.bench.send("", [srs], message("mailer-daemon@relaxed.test", srs, subject))
        self.assertEqual(result[srs][0], 250)
        self.assertEqual(result["DATA"][0], 250)
        m = self.delivered(subject)
        self.assertIsNotNone(m)
        self.assertEqual((m["recipients"], m["sender"]), (["original@sender.test"], f"mailer-daemon@{SRS}"))

    def test_forged_and_plain_srs_addresses_are_refused(self):
        forged = kumo.srs_encode("x" * 48, "victim@sender.test", SRS)
        for rcpt in (forged, f"mailer-daemon@{SRS}", f"postmaster@{SRS}"):
            with self.subTest(rcpt=rcpt):
                _, result = self.send(rcpt, sender="")
                self.assertEqual(result[rcpt][0], 550)

    def test_the_srs_domain_cannot_be_a_client_sender(self):
        # Otherwise relay_from of the SRS domain would make an open relay
        for rcpt in ("victim@elsewhere.test", "hello@alias.test"):
            with self.subTest(rcpt=rcpt):
                _, result = self.send(rcpt, sender=f"anything@{SRS}")
                self.assertEqual(result["MAIL"][0], 550)
                self.assertIn("reserved for forwarded mail", result["MAIL"][1])
                self.assertNotIn(rcpt, result)

    # -- safety ---------------------------------------------------------------

    def test_still_no_open_relay(self):
        _, result = self.send("victim@elsewhere.test")
        self.assertEqual(result["victim@elsewhere.test"][0], 550)
        self.assertIn("relaying not permitted", result["victim@elsewhere.test"][1])

    def test_loops_are_refused(self):
        _, result = self.send("hello@alias.test", extra_headers="X-NS8-Forwarded: mx.bench.test\r\n")
        self.assertEqual(result["DATA"][0], 554)
        hops = "".join(f"Received: from hop{i}.test by hop{i + 1}.test; Mon, 30 Nov 2026 10:00:00 +0000\r\n"
                       for i in range(26))
        _, result = self.send("hello@alias.test", extra_headers=hops)
        self.assertEqual(result["DATA"][0], 554)

    # -- authentication -------------------------------------------------------

    def test_spf_pass_aligned_is_a_dmarc_pass(self):
        subject, result = self.send("hello@alias.test")
        self.assertEqual(result["DATA"][0], 250)
        headers = message_from_string(self.delivered(subject)["data"])
        auth = " ".join(headers["Authentication-Results"].split())
        self.assertIn("spf=pass", auth)
        self.assertIn("dmarc=pass header.from=sender.test", auth)

    def test_dmarc_reject_policy_is_enforced(self):
        # From: strict.test (p=reject), envelope sender.test: SPF passes for
        # sender.test but is not aligned, no DKIM: DMARC fails, rejected
        result = self.bench.send("someone@sender.test", ["hello@alias.test"],
                                 message("ceo@strict.test", "hello@alias.test", "dmarc"))
        self.assertEqual(result["DATA"][0], 550, result)
        self.assertIn("DMARC policy of strict.test", result["DATA"][1])

    def test_dmarc_none_policy_is_forwarded_with_its_result(self):
        subject = f"t-{time.time_ns()}"
        result = self.bench.send("someone@sender.test", ["hello@alias.test"],
                                 message("info@relaxed.test", "hello@alias.test", subject))
        self.assertEqual(result["DATA"][0], 250)
        headers = message_from_string(self.delivered(subject)["data"])
        self.assertIn("dmarc=fail header.from=relaxed.test", " ".join(headers["Authentication-Results"].split()))


if __name__ == "__main__":
    unittest.main()
