# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Event streaming (imageroot/pypkg/kumomta_events.py, docs/events.md):
# validation, grant/revoke of the provider credentials, secrets, policy.
#
#   python3 -m unittest tests.test_events -v

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
import urllib.request  # noqa: F401 (imported before the agent stub below)
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ROOT / "imageroot/actions"
sys.path.insert(0, str(ROOT / "imageroot/pypkg"))


def read_envfile(path):
    with open(path) as fp:
        return dict(line.split("=", 1) for line in fp.read().splitlines() if "=" in line)


with patch.dict(sys.modules, {"agent": types.SimpleNamespace(SD_ERR="", SD_WARNING="", read_envfile=read_envfile)}):
    import kumomta_ns8 as kumo
events = kumo.kumomta_events

NATS_REC = {"module_id": "nats1", "host": "10.5.4.1", "port": "20001", "jetstream": "1", "tls": "0",
            "url": "nats://10.5.4.1:20001"}
KAFKA_REC = {"module_id": "kafka1", "host": "10.5.4.2", "port": "20002", "bootstrap": "10.5.4.2:20002",
             "security_protocol": "SASL_PLAINTEXT", "sasl_mechanism": "SCRAM-SHA-512,PLAIN"}


class Provider:
    """Stands in for agent.tasks.run against grant-client/revoke-client"""

    def __init__(self):
        self.calls = []
        self.fail = set()
        self.counter = 0

    def __call__(self, provider, action, data):
        self.calls.append((provider, action, data))
        if (provider, action) in self.fail:
            return {"exit_code": 1, "output": None}
        if action == events.REVOKE_ACTION:
            return {"exit_code": 0, "output": {}}
        self.counter += 1
        password = f"pw-{provider}-{self.counter}"
        if provider.startswith("nats"):
            return {"exit_code": 0, "output": {
                "client_id": "kumomta1", "username": "kumomta1", "password": password,
                "servers": ["nats://10.5.4.1:20001"], "jetstream": True, "tls": False,
                "publish": data["publish"], "subscribe": ["_INBOX.>"], "stream": data["stream"]}}
        return {"exit_code": 0, "output": {
            "client_id": "kumomta1", "username": "kumomta1", "password": password,
            "mechanism": "SCRAM-SHA-512", "security_protocol": "SASL_PLAINTEXT",
            "bootstrap_servers": ["10.5.4.2:20002"], "topics": data["topics"]}}

    def actions(self):
        return [(p, a) for p, a, _ in self.calls]


class EventsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        env = patch.dict(os.environ, {"MODULE_ID": "kumomta1", "MODULE_UUID": "uuid-1", "TCP_PORT": "8000"})
        env.start()
        self.addCleanup(env.stop)
        self.provider = Provider()
        run = patch.object(events, "run_task", side_effect=self.provider)
        run.start()
        self.addCleanup(run.stop)
        self.records = {"nats": {"nats1": dict(NATS_REC), "nats2": dict(NATS_REC, module_id="nats2")},
                        "kafka": {"kafka1": dict(KAFKA_REC)}}
        self.settings = dict(kumo.DEFAULTS, **{k: v for k, v in kumo.MANAGED_DEFAULTS.items()})
        self.settings["hostname"] = "mx.example.org"

    def reconcile(self, **changes):
        self.settings.update(changes)
        return events.reconcile(self.settings, records=self.records)

    # -- validation -------------------------------------------------------

    def errors(self, current=None, **changes):
        settings = dict(self.settings, **changes)
        return [(f, c) for f, _v, c in events.validation_errors(settings, current or self.settings,
                                                                  records=self.records)]

    def test_validation(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(events_mode="nimble"), [("events_nats", "required")])
        self.assertEqual(self.errors(events_mode="nimble", events_nats="nats9"), [("events_nats", "nats_not_found")])
        self.assertEqual(self.errors(events_mode="nimble", events_nats="nats1"), [])
        self.assertEqual(self.errors(events_mode="ultimate", events_nats="nats1"), [("events_kafka", "required")])
        self.assertEqual(self.errors(events_mode="ultimate", events_nats="nats1", events_kafka="kafka7"),
                         [("events_kafka", "kafka_not_found")])
        self.assertEqual(self.errors(events_mode="ultimate", events_nats="nats1", events_kafka="kafka1"), [])
        self.assertEqual(self.errors(events_mode="bogus"), [("events_mode", "invalid_events_mode")])
        self.assertIn(("events_kafka_topic", "invalid_topic"), self.errors(events_kafka_topic="a b"))
        self.assertIn(("events_kafka_topic", "invalid_topic"), self.errors(events_kafka_topic=".."))
        self.assertIn(("events_nats_types", "invalid_record_type"), self.errors(events_nats_types=["Nope"]))
        self.assertIn(("events_nats_max_age_hours", "invalid_hours"), self.errors(events_nats_max_age_hours=0))

    def test_direct_mode_needs_a_mechanism_of_kumomta(self):
        on = dict(events_mode="ultimate", events_nats="nats1", events_kafka="kafka1", events_kafka_mode="direct")
        self.assertEqual(self.errors(**on), [])
        self.records["kafka"]["kafka1"]["sasl_mechanism"] = "SCRAM-SHA-512"
        self.assertEqual(self.errors(**on), [("events_kafka_mode", "kafka_mechanism_unsupported")])
        # bridged needs no Kafka credentials in this module
        self.assertEqual(self.errors(**dict(on, events_kafka_mode="bridged")), [])

    def test_unchanged_provider_is_not_looked_up_again(self):
        # restore or clone: the provider may not be there yet
        current = dict(self.settings, events_mode="nimble", events_nats="nats9")
        self.assertEqual(self.errors(current=current, events_mode="nimble", events_nats="nats9"), [])

    # -- grants -----------------------------------------------------------

    def test_nimble_grants_once_and_stores_a_private_file(self):
        changed, warnings = self.reconcile(events_mode="nimble", events_nats="nats1")
        self.assertTrue(changed)
        self.assertEqual(warnings, [])
        provider, action, data = self.provider.calls[0]
        self.assertEqual((provider, action), ("nats1", "grant-client"))
        self.assertEqual(data["publish"], ["kumomta.kumomta1.>"])
        self.assertEqual(data["stream"], {"name": "KUMOMTA_KUMOMTA1", "subjects": ["kumomta.kumomta1.>"],
                                          "max_age_hours": 168, "max_bytes": 0})
        secret = Path("secrets/events_nats_password")
        self.assertEqual(secret.read_text(), "pw-nats1-1")
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        state = Path(events.STATE_FILE).read_text()
        self.assertNotIn("pw-nats1", state)
        # nothing changed: no new grant (it would rotate the password)
        self.assertEqual(self.reconcile(), (False, []))
        self.assertEqual(len(self.provider.calls), 1)

    def test_parameters_move_and_new_instance_grant_again(self):
        self.reconcile(events_mode="nimble", events_nats="nats1")
        self.reconcile(events_nats_max_age_hours=24)
        self.assertEqual(self.provider.calls[-1][2]["stream"]["max_age_hours"], 24)
        self.records["nats"]["nats1"]["host"] = "10.5.4.9"
        self.reconcile()
        self.assertEqual(len(self.provider.calls), 3)
        self.assertEqual(json.loads(Path(events.STATE_FILE).read_text())["nats"]["endpoint"], "10.5.4.9:20001")
        with patch.dict(os.environ, {"MODULE_ID": "kumomta2", "MODULE_UUID": "uuid-2"}):
            self.reconcile()
        # a clone never revokes the grant of its source
        self.assertEqual(self.provider.actions()[-1], ("nats1", "grant-client"))
        self.assertNotIn(("nats1", "revoke-client"), self.provider.actions())

    def test_switching_provider_revokes_the_old_one(self):
        self.reconcile(events_mode="nimble", events_nats="nats1")
        self.reconcile(events_nats="nats2")
        self.assertEqual(self.provider.actions()[-2:], [("nats1", "revoke-client"), ("nats2", "grant-client")])
        self.reconcile(events_mode="off")
        self.assertEqual(self.provider.actions()[-1], ("nats2", "revoke-client"))
        self.assertFalse(Path("secrets/events_nats_password").exists())
        self.assertEqual(json.loads(Path(events.STATE_FILE).read_text()), {})

    def test_ultimate_direct_and_bridged(self):
        self.reconcile(events_mode="ultimate", events_nats="nats1", events_kafka="kafka1", events_kafka_mode="direct")
        self.assertEqual(self.provider.actions(), [("nats1", "grant-client"), ("kafka1", "grant-client")])
        kafka = self.provider.calls[1][2]
        self.assertEqual(kafka, {"topics": [{"name": "kumomta.logs", "partitions": 3, "retention_hours": 720}],
                                 "produce": ["kumomta.logs"], "consume": [], "group_prefix": ""})
        toml = events.policy_toml(self.settings)
        # the record advertises PLAIN next to SCRAM: kumod uses PLAIN
        self.assertEqual(toml["kafka"]["sasl_mechanism"], "PLAIN")
        self.assertEqual(toml["kafka"]["bootstrap_servers"], "10.5.4.2:20002")
        self.assertTrue(toml["kafka"]["ready"])
        self.assertEqual(toml["nats"]["types"], {t: True for t in events.ULTIMATE_NATS_TYPES})
        # bridged: the Kafka credentials are revoked and deleted, NATS gets everything
        self.reconcile(events_kafka_mode="bridged")
        self.assertEqual(self.provider.actions()[-1], ("kafka1", "revoke-client"))
        self.assertFalse(Path("secrets/events_kafka_password").exists())
        toml = events.policy_toml(self.settings)
        self.assertNotIn("kafka", toml)
        self.assertTrue(toml["nats"]["all_types"])
        self.assertEqual(events.init_flags(self.settings), {"nats": True, "kafka": False})

    def test_unsupported_mechanism_is_revoked_at_once(self):
        self.records["kafka"]["kafka1"]["sasl_mechanism"] = "SCRAM-SHA-512"
        _, warnings = self.reconcile(events_mode="ultimate", events_nats="nats1", events_kafka="kafka1",
                                     events_kafka_mode="direct")
        self.assertEqual(warnings, [{"id": "events_kafka_mechanism_unsupported", "items": ["kafka1"]}])
        self.assertEqual(self.provider.actions()[-1], ("kafka1", "revoke-client"))
        self.assertFalse(Path("secrets/events_kafka_password").exists())
        self.assertEqual(events.status(self.settings)["kafka"]["error"], "kafka_mechanism_unsupported")

    def test_failures_are_warnings_and_keep_working_credentials(self):
        self.provider.fail.add(("nats1", "grant-client"))
        changed, warnings = self.reconcile(events_mode="nimble", events_nats="nats1")
        self.assertEqual(warnings, [{"id": "events_grant_failed", "items": ["nats1"]}])
        self.assertFalse(events.status(self.settings)["nats"]["ready"])
        self.provider.fail.clear()
        self.reconcile()
        self.assertTrue(events.status(self.settings)["nats"]["ready"])
        # the record moved but the provider fails: keep what works
        self.provider.fail.add(("nats1", "grant-client"))
        self.records["nats"]["nats1"]["port"] = "20009"
        self.reconcile()
        status = events.status(self.settings)["nats"]
        self.assertTrue(status["ready"])
        self.assertEqual(status["error"], "grant_failed")
        del self.records["nats"]["nats1"]
        _, warnings = self.reconcile()
        self.assertEqual(warnings, [{"id": "events_provider_not_found", "items": ["nats1"]}])

    def test_module_removed_forgets_the_credentials(self):
        self.reconcile(events_mode="nimble", events_nats="nats1")
        self.assertFalse(events.module_removed({"module": "nats7"}))
        self.assertTrue(events.module_removed({"module": "nats1"}))
        self.assertFalse(Path("secrets/events_nats_password").exists())
        self.assertEqual(events.status(self.settings)["nats"]["error"], "provider_not_found")
        self.assertNotIn("events_nats_password", events.policy_keys(self.settings))

    def test_openbao_backend(self):
        self.settings.update(vault_enabled=True, vault_address="http://bao.example:8200")
        kumo.write_openbao_env("http://bao.example:8200", "t0ken")
        written = {}
        with patch.object(kumo, "openbao_write", side_effect=lambda s, path, value, **kw: written.update({path: value})):
            self.reconcile(events_mode="nimble", events_nats="nats1")
        self.assertEqual(written, {"kumomta/events_nats": "pw-nats1-1"})
        self.assertFalse(Path("secrets/events_nats_password").exists())
        self.assertEqual(events.policy_keys(self.settings)["events_nats_password"],
                         {"vault_mount": "secret", "vault_path": "kumomta/events_nats"})
        # OpenBao off: no local copy, the credentials are granted again
        self.settings["vault_enabled"] = False
        self.reconcile()
        self.assertEqual(Path("secrets/events_nats_password").read_text(), "pw-nats1-2")
        self.assertEqual(events.policy_keys(self.settings)["events_nats_password"],
                         "/opt/kumomta/etc/secrets/events_nats_password")

    # -- policy -----------------------------------------------------------

    def test_rendered_policy(self):
        with patch.object(kumo, "cluster_info", return_value=("", "")):
            files = kumo.render(self.settings, str(ROOT / "imageroot/templates/init.lua"))
            self.assertNotIn("events", kumo.init_settings(self.settings))
            self.assertIn("events.toml", files)
            self.reconcile(events_mode="nimble", events_nats="nats1", events_nats_types=["Bounce"])
            files = kumo.render(self.settings, str(ROOT / "imageroot/templates/init.lua"))
        self.assertIn('events_nats_password = "/opt/kumomta/etc/secrets/events_nats_password"', files["init.lua"])
        self.assertIn("events = {\n    nats = true,\n    kafka = false,", files["init.lua"])
        self.assertNotIn("pw-nats1", "".join(files.values()))
        self.assertIn('"subject_prefix" = "kumomta.kumomta1"', files["events.toml"])
        self.assertIn('["nats"."types"]\n"Bounce" = true', files["events.toml"])

    def test_nats_types(self):
        s = dict(self.settings, events_mode="nimble")
        self.assertEqual(events.nats_types(s), [])
        self.assertEqual(events.nats_types(dict(s, events_nats_types=["Rejection", "Bounce"])), ["Bounce", "Rejection"])
        s["events_mode"] = "ultimate"
        self.assertEqual(events.nats_types(dict(s, events_kafka_mode="direct")), events.ULTIMATE_NATS_TYPES)
        self.assertEqual(events.nats_types(dict(s, events_kafka_mode="bridged", events_nats_types=["Bounce"])), [])

    def test_schemas_know_the_settings(self):
        props = json.loads((ACTIONS / "configure-module/validate-input.json").read_text())["properties"]
        out = json.loads((ACTIONS / "get-configuration/validate-output.json").read_text())["properties"]
        for key in events.DEFAULTS:
            self.assertIn(key, props)
            self.assertIn(key, out)
        self.assertEqual(props["events_mode"]["enum"], events.MODES)
        self.assertEqual(props["events_kafka_mode"]["enum"], events.KAFKA_MODES)
        self.assertEqual(props["events_nats_types"]["items"]["enum"], events.RECORD_TYPES)
        for action in ("list-nats-modules", "list-kafka-modules"):
            steps = [p for p in (ACTIONS / action).iterdir() if p.name[:2].isdigit()]
            self.assertTrue(steps and all(os.access(p, os.X_OK) for p in steps))
        try:
            import jsonschema
        except ImportError:
            return
        self.reconcile(events_mode="nimble", events_nats="nats1")
        schema = {"type": "object", "properties": {"events_status": out["events_status"]}}
        jsonschema.validate({"events_status": events.status(self.settings)}, schema)


if __name__ == "__main__":
    unittest.main()
