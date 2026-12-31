"""Verify legacy settings and a queued message across the runtime pin."""

import json
import unittest
from unittest.mock import patch

from kumod_bench import Bench, SmtpSink, docker_available, kumo, message

PREVIOUS_IMAGE = "ghcr.io/kumocorp/kumomta:2026.09.29-b90d8bc1"


class RuntimeUpgradeTest(unittest.TestCase):
    def test_read_legacy_settings(self):
        for value, expected in [("0m", "20m"), ("00 minutes", "20m"), ("15s", "15s")]:
            with self.subTest(value=value), patch("builtins.open", unittest.mock.mock_open(
                read_data=json.dumps({
                    "retry_interval": value,
                    "rspamd_url": "https://scanner.example.org/checkv2",
                    "inbound_spam_check": True,
                })
            )):
                settings = kumo.load_settings()
                self.assertEqual(settings["retry_interval"], expected)
                self.assertEqual(settings["scanner_mode"], "disabled")
                self.assertEqual(settings["scanner_providers"], [])
                self.assertEqual(settings["rspamd_url"], "https://scanner.example.org/checkv2")
                self.assertTrue(settings["inbound_spam_check"])

    @unittest.skipUnless(docker_available(), "Container engine is not available")
    def test_localdisk_queue_survives_upgrade(self):
        bench = Bench()
        recipient = "original@deferred.bench.test"
        sender = "sender@example.org"
        bench.settings.update(
            inbound_routes=[{"domain": "deferred.bench.test", "host": bench.sink_host, "port": bench.sink_port}],
        )
        try:
            bench.prepare()
            bench.render()
            bench.start_kumod(PREVIOUS_IMAGE)
            self.assertEqual(bench.send(sender, [recipient], message(sender, recipient, "Pre-upgrade queue"))["DATA"][0], 250)
            bench.stop_kumod(graceful=True)

            # The sink was absent when the September image accepted the
            # message. The December image is its only possible deliverer.
            bench.sink = SmtpSink(bench.sink_port)
            bench.start_kumod()
            self.assertIn("uses the deprecated LocalDisk kind", bench.logs())
            deliveries = bench.sink.wait(1, timeout=40)
            self.assertEqual(len(deliveries), 1)
            self.assertEqual(deliveries[0]["recipients"], [recipient])
            self.assertIn("Subject: Pre-upgrade queue", deliveries[0]["data"])
        finally:
            bench.stop()
