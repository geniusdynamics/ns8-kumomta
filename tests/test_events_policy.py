# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Event streaming in the real policy (docs/events.md): kumod of the pinned
# image runs the rendered init.lua (tests/kumod_bench.py) and publishes its
# log records to a NATS JetStream server and to a Kafka broker, both in
# Docker. Skipped without Docker.
#
#   python3 -m unittest tests.test_events_policy -v

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kumod_bench import Bench, docker_available, free_port, kumo, message  # noqa: E402
from nats_wire import NatsClient, NatsServer, header  # noqa: E402

MODULE_ID = "kumomta1"
STREAM = "KUMOMTA_KUMOMTA1"
KAFKA_IMAGE = "docker.io/apache/kafka:4.4.0"


def make_bench(settings):
    bench = Bench(settings=dict(kumo.MANAGED_DEFAULTS, **settings))
    bench.settings["inbound_routes"] = [{"domain": "events.test", "host": bench.sink_host,
                                         "port": bench.sink_port}]
    return bench


def write_state(bench, state):
    (bench.base / "events.json").write_text(json.dumps(state))


def nats_entry(port, generation="g1"):
    return {"module_id": "nats1", "granted_to": MODULE_ID, "granted_uuid": "", "username": "kumomta1",
            "servers": [f"nats://127.0.0.1:{port}"], "tls": False, "stream": STREAM,
            "generation": generation, "store": "file", "endpoint": f"127.0.0.1:{port}"}


@unittest.skipUnless(docker_available(), "Docker is not available")
class NatsSinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, {"MODULE_ID": MODULE_ID})
        cls.env.start()
        cls.nats_port = free_port()
        cls.nats = NatsServer(cls.nats_port, {"kumomta1": "nats-pass-1", "admin": "admin-pass"}).start()
        admin = NatsClient(cls.nats_port, "admin", "admin-pass")
        out = admin.create_stream(STREAM, ["kumomta.kumomta1.>"])
        assert "error" not in out, out
        admin.close()
        bench = make_bench({"events_mode": "nimble", "events_nats": "nats1"})
        write_state(bench, {"nats": nats_entry(cls.nats_port)})
        bench.extra_secrets["events_nats_password"] = "nats-pass-1"
        cls.bench = bench.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.bench.__exit__(None, None, None)
        cls.nats.stop()
        cls.env.stop()

    def records(self, subject_text, count, timeout=60):
        """Stream messages whose payload mentions subject_text"""
        end = time.time() + timeout
        found = []
        while time.time() < end:
            client = NatsClient(self.nats_port, "admin", "admin-pass")
            try:
                found = [m for m in client.stream_messages(STREAM) if subject_text.encode() in m[2]]
            finally:
                client.close()
            if len(found) >= count:
                return found
            time.sleep(1)
        return found

    def send(self):
        subject = f"ev-{time.time_ns()}"
        result = self.bench.send("someone@sender.test", ["user@events.test"],
                                 message("someone@sender.test", "user@events.test", subject))
        self.assertEqual(result["DATA"][0], 250, result)
        return subject

    def test_1_every_type_is_published_with_its_subject(self):
        subject = self.send()
        found = self.records(subject, 2)
        subjects = sorted(m[0] for m in found)
        self.assertEqual(subjects, ["kumomta.kumomta1.delivery", "kumomta.kumomta1.reception"],
                         self.bench.logs()[-4000:] + self.nats.logs()[-2000:])
        for subj, headers, payload in found:
            record = json.loads(payload)
            self.assertEqual(subj, "kumomta.kumomta1." + record["type"].lower())
            self.assertEqual(header(headers, "Kumo-Record-Type"), record["type"])
            self.assertEqual(header(headers, "Kumo-Message-Id"), record["id"])
            self.assertEqual(len(header(headers, "Nats-Msg-Id")), 64)
            self.assertEqual(record["headers"]["Subject"], subject)
        # The local disk logs stay on
        logs = list((self.bench.base / "logs").iterdir())
        self.assertTrue(logs)

    def test_2_record_types_apply_with_an_epoch_bump(self):
        self.bench.settings["events_nats_types"] = ["Delivery"]
        cwd = os.getcwd()
        self.bench.bump_epoch()
        self.assertEqual(os.getcwd(), cwd)
        time.sleep(2)
        subject = self.send()
        found = self.records(subject, 1)
        time.sleep(3)
        found = self.records(subject, 1, timeout=1)
        self.assertEqual([m[0] for m in found], ["kumomta.kumomta1.delivery"])
        self.bench.settings["events_nats_types"] = []
        self.bench.bump_epoch()

    def test_3_records_wait_for_credentials_and_are_not_lost(self):
        # A grant that is not there yet: the records stay spooled, then a
        # new grant (new generation) delivers them
        write_state(self.bench, {"nats": dict(nats_entry(self.nats_port, "g2"), username="")})
        self.bench.bump_epoch()
        time.sleep(2)
        subject = self.send()
        time.sleep(5)
        self.assertEqual(self.records(subject, 1, timeout=1), [])
        write_state(self.bench, {"nats": nats_entry(self.nats_port, "g3")})
        self.bench.bump_epoch()
        # retry_interval of the hook queue: 1 minute, with jitter
        found = self.records(subject, 2, timeout=150)
        self.assertEqual(len(found), 2, self.bench.logs()[-4000:])


@unittest.skipUnless(docker_available(), "Docker is not available")
class KafkaSinkTest(unittest.TestCase):
    """ultimate + direct against a single-node Kafka broker (the image
    default: PLAINTEXT listener, topics created on first use). The SASL
    settings of the producer are the same as with ns8-kafka."""

    @classmethod
    def setUpClass(cls):
        cls.env = patch.dict(os.environ, {"MODULE_ID": MODULE_ID})
        cls.env.start()
        cls.kafka = None
        if subprocess.run(["docker", "image", "inspect", KAFKA_IMAGE], capture_output=True).returncode:
            subprocess.run(["docker", "pull", "-q", KAFKA_IMAGE], check=True, capture_output=True)
        out = subprocess.run(["docker", "run", "--detach", "--network=host", KAFKA_IMAGE],
                             check=True, capture_output=True, text=True)
        cls.kafka = out.stdout.strip()
        cls.wait_kafka()
        bench = make_bench({"events_mode": "ultimate", "events_nats": "nats1", "events_kafka": "kafka1",
                            "events_kafka_mode": "direct", "events_kafka_topic": "kumomta.logs"})
        write_state(bench, {"kafka": {
            "module_id": "kafka1", "granted_to": MODULE_ID, "granted_uuid": "", "username": "kumomta1",
            "bootstrap_servers": ["127.0.0.1:9092"], "mechanism": "PLAIN", "security_protocol": "PLAINTEXT",
            "topic": "kumomta.logs", "generation": "k1", "store": "file", "endpoint": "127.0.0.1:9092"}})
        bench.extra_secrets["events_kafka_password"] = "kafka-pass-1"
        cls.bench = bench.__enter__()

    @classmethod
    def wait_kafka(cls, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            out = subprocess.run(["docker", "exec", cls.kafka, "/opt/kafka/bin/kafka-topics.sh",
                                  "--bootstrap-server", "127.0.0.1:9092", "--list"], capture_output=True)
            if out.returncode == 0:
                return
            time.sleep(2)
        raise RuntimeError("Kafka did not start")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "bench", None):
            cls.bench.__exit__(None, None, None)
        if cls.kafka:
            subprocess.run(["docker", "rm", "-f", cls.kafka], capture_output=True)
        cls.env.stop()

    def test_records_are_produced_with_the_message_id_as_key(self):
        subject = f"ev-{time.time_ns()}"
        result = self.bench.send("someone@sender.test", ["user@events.test"],
                                 message("someone@sender.test", "user@events.test", subject))
        self.assertEqual(result["DATA"][0], 250)
        lines = []
        end = time.time() + 90
        while time.time() < end:
            out = subprocess.run(["docker", "exec", self.kafka, "/opt/kafka/bin/kafka-console-consumer.sh",
                                  "--bootstrap-server", "127.0.0.1:9092", "--topic", "kumomta.logs",
                                  "--from-beginning", "--timeout-ms", "8000", "--property", "print.key=true",
                                  "--property", "key.separator=|"], capture_output=True, text=True)
            lines = [line for line in out.stdout.splitlines() if subject in line]
            if len(lines) >= 2:
                break
            time.sleep(2)
        self.assertGreaterEqual(len(lines), 2, self.bench.logs()[-4000:])
        types = set()
        for line in lines:
            key, _, payload = line.partition("|")
            record = json.loads(payload)
            self.assertEqual(key, record["id"])
            types.add(record["type"])
        self.assertEqual(types, {"Reception", "Delivery"})


if __name__ == "__main__":
    unittest.main()
