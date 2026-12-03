# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# Inbound address rules, forwarding destinations, SRS and the rendered
# inbound_rules.toml (docs/inbound-routing.md). No node and no Docker
# needed: tests/test_inbound_policy.py runs the policy itself.

import copy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
import tomllib
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "imageroot/pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock()}):
    import kumomta_ns8 as kumo

TEMPLATE = Path(__file__).resolve().parents[1] / "imageroot/templates/init.lua"
KEY = "k" * 48


def base_settings(**extra):
    settings = copy.deepcopy(kumo.DEFAULTS)
    settings.update(copy.deepcopy(kumo.MANAGED_DEFAULTS))
    settings.update({"hostname": "mx.example.net", "srs_domain": "fwd.example.net"})
    settings.update(extra)
    return settings


def verified(settings, address="me@gmail.example", owner=""):
    dest, _ = kumo.add_destination(settings, address, owner)
    kumo.confirm_destination(settings, dest["id"])
    return dest


class RuleValidationTest(unittest.TestCase):
    def test_forward_rule_is_normalized(self):
        s = base_settings()
        dest = verified(s)
        rule = kumo.add_rule(s, {"domain": "Example.ORG.", "local_part": "Hello", "action": "forward",
                                 "destinations": [dest["id"]]})
        self.assertTrue(rule["id"].startswith("r"))
        self.assertEqual((rule["domain"], rule["local_part"], rule["match"]), ("example.org", "hello", "exact"))
        self.assertTrue(rule["enabled"])
        self.assertEqual(kumo.rule_view(s, rule)["address"], "hello@example.org")
        self.assertEqual(kumo.rule_view(s, rule)["state"], "active")

    def test_errors(self):
        s = base_settings(inbound_routes=[{"domain": "internal.example", "host": "10.0.0.5", "port": 25}],
                          bounce_domain="bounces.example.net",
                          domains=[{"domain": "news.example", "selector": "kumo1"}])
        dest = verified(s)
        cases = [
            ({"domain": "*.example.org", "local_part": "a", "action": "reject"}, "invalid_domain"),
            ({"domain": "fwd.example.net", "local_part": "a", "action": "reject"}, "reserved_domain"),
            ({"domain": "bounces.example.net", "local_part": "a", "action": "reject"}, "reserved_domain"),
            ({"domain": "bounces.news.example", "local_part": "a", "action": "reject"}, "reserved_domain"),
            ({"domain": "example.org", "match": "regex", "local_part": "a", "action": "reject"}, "invalid_match"),
            ({"domain": "example.org", "local_part": "", "action": "reject"}, "invalid_local_part"),
            ({"domain": "example.org", "local_part": "a b", "action": "reject"}, "invalid_local_part"),
            ({"domain": "example.org", "local_part": "a" * 65, "action": "reject"}, "invalid_local_part"),
            ({"domain": "example.org", "local_part": "a", "action": "bounce"}, "invalid_action"),
            ({"domain": "example.org", "local_part": "a", "action": "forward"}, "invalid_destinations"),
            ({"domain": "example.org", "local_part": "a", "action": "forward", "destinations": ["dx"]},
             "destination_not_found"),
            ({"domain": "example.org", "local_part": "a", "action": "forward",
              "destinations": [dest["id"], dest["id"]]}, "invalid_destinations"),
            ({"domain": "example.org", "local_part": "a", "action": "relay"}, "inbound_route_required"),
            ({"domain": "example.org", "local_part": "a", "action": "reject", "expires_at": "tomorrow"},
             "invalid_expires_at"),
            ({"domain": "example.org", "local_part": "a", "action": "reject", "owner": "nobody"},
             "integration_not_found"),
            ({"domain": "example.org", "local_part": "a", "action": "reject", "tenant": "with space"},
             "invalid_tenant"),
            ({"domain": "example.org", "local_part": "a", "action": "reject", "label": "x" * 129},
             "invalid_label"),
        ]
        for data, code in cases:
            with self.subTest(code=code, data=data):
                with self.assertRaises(kumo.InboundError) as ctx:
                    kumo.add_rule(s, data)
                self.assertEqual(ctx.exception.code, code)
        self.assertEqual(s["inbound_rules"], [])

    def test_forward_requires_the_srs_domain(self):
        s = base_settings(srs_domain="")
        dest = verified(s)
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "forward",
                              "destinations": [dest["id"]]})
        self.assertEqual(ctx.exception.code, "srs_domain_required")

    def test_relay_with_an_inbound_route(self):
        s = base_settings(inbound_routes=[{"domain": "internal.example", "host": "10.0.0.5", "port": 25}])
        rule = kumo.add_rule(s, {"domain": "internal.example", "match": "catch_all", "action": "relay",
                                 "local_part": "ignored"})
        self.assertEqual((rule["local_part"], rule["destinations"]), ("", []))

    def test_duplicates_are_refused_and_update_keeps_identity(self):
        s = base_settings()
        rule = kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "reject"})
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "drop"})
        self.assertEqual(ctx.exception.code, "rule_exists")
        # Same local part with another match type is a different rule
        kumo.add_rule(s, {"domain": "example.org", "match": "prefix", "local_part": "a", "action": "drop"})
        updated = kumo.update_rule(s, rule["id"], {"action": "drop", "enabled": False, "owner": "x"})
        self.assertEqual((updated["id"], updated["action"], updated["enabled"], updated["owner"]),
                         (rule["id"], "drop", False, ""))
        self.assertEqual(kumo.rule_view(s, updated)["state"], "disabled")
        kumo.remove_rule(s, rule["id"])
        self.assertIsNone(kumo.find_rule(s, rule["id"]))
        with self.assertRaises(kumo.InboundError):
            kumo.remove_rule(s, rule["id"])

    def test_owner_scoping(self):
        s = base_settings(integrations=[{"name": "platform1", "scopes": ["inbound"]}])
        mine = verified(s, "a@dest.example", owner="platform1")
        admin = verified(s, "b@dest.example")
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "forward",
                              "destinations": [admin["id"]], "owner": "platform1"})
        self.assertEqual(ctx.exception.code, "destination_not_found")
        rule = kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "forward",
                                 "destinations": [mine["id"]], "owner": "platform1"})
        with self.assertRaises(kumo.InboundError):
            kumo.update_rule(s, rule["id"], {"enabled": False}, owner="other")
        with self.assertRaises(kumo.InboundError):
            kumo.remove_rule(s, rule["id"], owner="")


class DestinationTest(unittest.TestCase):
    def test_token_confirms_once(self):
        s = base_settings()
        dest, token = kumo.add_destination(s, "Me@Gmail.Example")
        self.assertEqual((dest["address"], dest["status"]), ("Me@gmail.example", "pending"))
        self.assertEqual(dest["token_sha256"], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn("token_sha256", kumo.destination_view(s, dest))
        with self.assertRaises(kumo.InboundError):
            kumo.confirm_destination(s, token="wrong")
        kumo.confirm_destination(s, token=token)
        self.assertEqual(dest["status"], "verified")
        self.assertTrue(dest["verified_at"])
        self.assertNotIn("token_sha256", dest)
        with self.assertRaises(kumo.InboundError):
            kumo.confirm_destination(s, token=token)

    def test_expired_token(self):
        s = base_settings()
        dest, token = kumo.add_destination(s, "me@gmail.example")
        dest["token_expires"] = int(time.time()) - 1
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.confirm_destination(s, token=token)
        self.assertEqual(ctx.exception.code, "invalid_token")

    def test_errors(self):
        s = base_settings()
        kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "reject"})
        for address, code in (("not-an-address", "invalid_address"), ("a@example.org", "local_destination"),
                              ("a@fwd.example.net", "local_destination")):
            with self.subTest(address=address):
                with self.assertRaises(kumo.InboundError) as ctx:
                    kumo.add_destination(s, address)
                self.assertEqual(ctx.exception.code, code)
        kumo.add_destination(s, "me@gmail.example")
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.add_destination(s, "ME@gmail.example")
        self.assertEqual(ctx.exception.code, "destination_exists")

    def test_a_destination_in_use_is_not_removed(self):
        s = base_settings()
        dest = verified(s)
        rule = kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "forward",
                                 "destinations": [dest["id"]]})
        self.assertEqual(kumo.destination_view(s, dest)["rules"], [rule["id"]])
        with self.assertRaises(kumo.InboundError) as ctx:
            kumo.remove_destination(s, dest["id"])
        self.assertEqual(ctx.exception.code, "destination_in_use")
        kumo.remove_rule(s, rule["id"])
        kumo.remove_destination(s, dest["id"])
        self.assertEqual(s["forward_destinations"], [])

    def test_confirmation_message(self):
        s = base_settings(api_host="mta-api.example.net")
        dest, token = kumo.add_destination(s, "me@gmail.example")
        url = kumo.confirmation_url(s, token)
        self.assertEqual(url, f"https://mta-api.example.net/api/v1/confirm-destination/{token}")
        message = kumo.confirmation_message(s, dest, url)
        self.assertEqual(message["recipients"], [{"email": "me@gmail.example"}])
        self.assertEqual(message["envelope_sender"], "postmaster@fwd.example.net")
        self.assertIn(url, message["content"]["text_body"])
        self.assertEqual(kumo.confirmation_url(base_settings(), token), "")


class SrsTest(unittest.TestCase):
    def test_round_trip(self):
        now = 1_800_000_000
        address = kumo.srs_encode(KEY, "Some.One+tag@Sender.Example", "fwd.example.net", now=now)
        local, _, domain = address.rpartition("@")
        self.assertEqual(domain, "fwd.example.net")
        self.assertTrue(local.startswith("SRS0="))
        self.assertEqual(kumo.srs_decode(KEY, local, now=now), "Some.One+tag@Sender.Example")
        # Case changes in transit do not matter, the original case is kept
        self.assertEqual(kumo.srs_decode(KEY, local.lower(), now=now), "some.one+tag@sender.example")

    def test_a_local_part_with_equal_signs(self):
        local = kumo.srs_encode(KEY, "a=b=c@x.example", "fwd.example.net").partition("@")[0]
        self.assertEqual(kumo.srs_decode(KEY, local), "a=b=c@x.example")

    def test_forged_or_expired(self):
        now = 1_800_000_000
        local = kumo.srs_encode(KEY, "user@sender.example", "fwd.example.net", now=now).partition("@")[0]
        tampered = local.replace("sender.example", "victim.example")
        self.assertIsNone(kumo.srs_decode(KEY, tampered, now=now))
        self.assertIsNone(kumo.srs_decode("other" * 10, local, now=now))
        self.assertEqual(kumo.srs_decode(KEY, local, now=now + 21 * 86400), "user@sender.example")
        self.assertIsNone(kumo.srs_decode(KEY, local, now=now + 22 * 86400))
        for value in ("user", "SRS1=x=y=z=w", "SRS0=abc=1=sender.example", "SRS0=AAAAAA=!!=d=u"):
            self.assertIsNone(kumo.srs_decode(KEY, value, now=now))

    def test_the_key_is_created_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                key = kumo.ensure_srs_key()
                self.assertEqual(len(key), 48)
                self.assertEqual(kumo.ensure_srs_key(), key)
                self.assertEqual(os.stat("secrets/srs_key").st_mode & 0o777, 0o600)
            finally:
                os.chdir(cwd)


class PolicyDataTest(unittest.TestCase):
    def test_rules_by_domain_and_state(self):
        now = time.time()
        s = base_settings()
        ok = verified(s, "ok@dest.example")
        pending, _ = kumo.add_destination(s, "pending@dest.example")
        kumo.add_rule(s, {"domain": "example.org", "local_part": "hello", "action": "forward",
                          "destinations": [ok["id"]], "tenant": "t1"})
        kumo.add_rule(s, {"domain": "example.org", "local_part": "new", "action": "forward",
                          "destinations": [pending["id"]]})
        kumo.add_rule(s, {"domain": "example.org", "local_part": "off", "action": "drop", "enabled": False})
        kumo.add_rule(s, {"domain": "example.org", "local_part": "old", "action": "drop",
                          "expires_at": "2020-01-01T00:00:00Z"})
        kumo.add_rule(s, {"domain": "example.org", "local_part": "soon", "action": "drop",
                          "expires_at": "2999-01-01T00:00:00Z"})
        kumo.add_rule(s, {"domain": "example.org", "match": "prefix", "local_part": "s", "action": "reject"})
        kumo.add_rule(s, {"domain": "example.org", "match": "prefix", "local_part": "sales-", "action": "drop"})
        kumo.add_rule(s, {"domain": "other.example", "match": "catch_all", "action": "drop"})
        data = kumo.inbound_policy_data(s, now)
        dom = data["domain"]["example.org"]
        self.assertEqual(dom["exact"]["hello"]["to"], ["ok@dest.example"])
        self.assertEqual(dom["exact"]["hello"]["tenant"], "t1")
        self.assertEqual(dom["exact"]["new"]["action"], "unverified")
        self.assertNotIn("off", dom["exact"])
        self.assertNotIn("old", dom["exact"])
        self.assertEqual(dom["exact"]["soon"]["expires"], kumo.parse_utc("2999-01-01T00:00:00Z"))
        self.assertEqual([e["value"] for e in dom["prefix"]], ["sales-", "s"])
        self.assertEqual(data["domain"]["other.example"]["catch_all"]["action"], "drop")
        self.assertEqual((data["srs_domain"], data["max_received"]), ("fwd.example.net", 25))
        self.assertNotIn("arc", data)

    def test_arc_key(self):
        s = base_settings(domains=[{"domain": "fwd.example.net", "selector": "kumo1"}],
                          forward_arc_domain="fwd.example.net")
        self.assertEqual(kumo.inbound_policy_data(s)["arc"], {
            "domain": "fwd.example.net", "selector": "kumo1",
            "filename": "/opt/kumomta/etc/dkim/fwd.example.net/kumo1.key"})

    def test_rendered_file(self):
        s = base_settings()
        dest = verified(s, "ok@dest.example")
        kumo.add_rule(s, {"domain": "example.org", "local_part": "hello", "action": "forward",
                          "destinations": [dest["id"]]})
        kumo.add_rule(s, {"domain": "example.org", "match": "suffix", "local_part": "-billing", "action": "drop"})
        with patch.dict(os.environ, {"TCP_PORT": "20001"}), \
                patch.object(kumo, "cluster_info", return_value=("", "")), \
                patch.object(kumo, "read_cluster_state", return_value={}):
            files = kumo.render(s, str(TEMPLATE))
        data = tomllib.loads(files["inbound_rules.toml"])
        self.assertEqual(data["domain"]["example.org"]["exact"]["hello"]["to"], ["ok@dest.example"])
        self.assertEqual(data["domain"]["example.org"]["suffix"][0]["value"], "-billing")
        self.assertIn('srs_key = "/opt/kumomta/etc/secrets/srs_key"', files["init.lua"])
        self.assertIn("smtp_server_rcpt_to", files["init.lua"])

    def test_managed_settings_stay_out_of_configure_module(self):
        s = base_settings()
        verified(s)
        self.assertNotIn("inbound_rules", kumo.DEFAULTS)
        self.assertNotIn("forward_destinations", kumo.DEFAULTS)
        with patch.object(kumo, "read_smtp_users", return_value={}):
            payload = kumo.configure_payload(s)
        self.assertNotIn("inbound_rules", payload)
        self.assertNotIn("forward_destinations", payload)
        self.assertEqual(payload["srs_domain"], "fwd.example.net")

    def test_load_settings_has_the_managed_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                settings = kumo.load_settings()
            finally:
                os.chdir(cwd)
        self.assertEqual((settings["inbound_rules"], settings["forward_destinations"]), ([], []))


class ConfirmationPageTest(unittest.TestCase):
    """The confirmation link served by kumomta-api, over HTTP"""

    def setUp(self):
        import runpy
        import threading
        from http.server import ThreadingHTTPServer
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        s = base_settings(api_host="mta-api.example.net")
        self.dest, self.token = kumo.add_destination(s, "me@gmail.example")
        kumo.save_settings(s)
        with patch.dict(sys.modules, {"kumomta_ns8": kumo}):
            handler = runpy.run_path(str(ACTIONS.parent / "bin/kumomta-api"))["Handler"]
        self.apply = patch.object(kumo, "apply_policy")
        self.applied = self.apply.start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1/confirm-destination/"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.apply.stop()
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def request(self, token, method="GET"):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + token, method=method, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode(), resp.headers
        except urllib.error.HTTPError as ex:
            return ex.code, ex.read().decode(), ex.headers

    def status(self):
        return kumo.find_destination(kumo.load_settings(), self.dest["id"])["status"]

    def test_get_shows_a_button_and_changes_nothing(self):
        code, body, headers = self.request(self.token)
        self.assertEqual(code, 200)
        self.assertIn("me@gmail.example", body)
        self.assertIn('<form method="post">', body)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.status(), "pending")
        self.applied.assert_not_called()

    def test_post_confirms_once(self):
        code, body, _ = self.request(self.token, "POST")
        self.assertEqual(code, 200)
        self.assertIn("Forwarding confirmed", body)
        self.assertEqual(self.status(), "verified")
        self.applied.assert_called_once()
        code, _, _ = self.request(self.token, "POST")
        self.assertEqual(code, 404)
        code, _, _ = self.request(self.token)
        self.assertEqual(code, 404)

    def test_the_token_is_not_logged(self):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.request(self.token)
            self.request(self.token, "POST")
        self.assertIn("/confirm-destination/<token>", err.getvalue())
        self.assertNotIn(self.token, err.getvalue())

    def test_wrong_token_and_html_escaping(self):
        code, body, _ = self.request("<script>")
        self.assertEqual(code, 404)
        self.assertNotIn("<script>", body)
        self.assertEqual(self.status(), "pending")

    def test_no_authentication_needed_but_other_paths_still_need_it(self):
        import urllib.error
        import urllib.request
        url = self.base.replace("confirm-destination/", "domains")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(url, timeout=5)
        self.assertEqual(ctx.exception.code, 401)


ACTIONS = Path(__file__).resolve().parents[1] / "imageroot/actions"
INBOUND_ACTIONS = ["list-inbound-rules", "add-inbound-rule", "update-inbound-rule", "remove-inbound-rule",
                   "list-destinations", "add-destination", "resend-destination-confirmation",
                   "confirm-destination", "remove-destination"]


class ActionSchemaTest(unittest.TestCase):
    """The schemas of the new actions are valid, their examples pass, and
    the views returned by the shared code match the output schemas."""

    @classmethod
    def setUpClass(cls):
        try:
            import jsonschema
        except ImportError:
            raise unittest.SkipTest("jsonschema is not installed")
        cls.jsonschema = jsonschema

    def schema(self, action, kind):
        import json
        path = ACTIONS / action / f"validate-{kind}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_examples_and_steps(self):
        for action in INBOUND_ACTIONS:
            with self.subTest(action=action):
                steps = [p for p in (ACTIONS / action).iterdir() if p.name[:2].isdigit()]
                self.assertTrue(steps and all(os.access(p, os.X_OK) for p in steps))
                for kind in ("input", "output"):
                    schema = self.schema(action, kind)
                    if schema is None:
                        continue
                    self.jsonschema.Draft7Validator.check_schema(schema)
                    for example in schema.get("examples", []):
                        self.jsonschema.validate(example, schema)

    def test_views_match_the_output_schemas(self):
        s = base_settings()
        dest = verified(s)
        pending, _ = kumo.add_destination(s, "later@dest.example")
        rule = kumo.add_rule(s, {"domain": "example.org", "local_part": "a", "action": "forward",
                                 "destinations": [dest["id"]], "expires_at": "2999-01-01T00:00:00Z"})
        kumo.add_rule(s, {"domain": "example.org", "match": "catch_all", "action": "reject"})
        self.jsonschema.validate(kumo.rule_view(s, rule), self.schema("add-inbound-rule", "output"))
        self.jsonschema.validate({"rules": [kumo.rule_view(s, r) for r in s["inbound_rules"]],
                                  "srs_domain": s["srs_domain"], "forwarding_enabled": True},
                                 self.schema("list-inbound-rules", "output"))
        self.jsonschema.validate({"destinations": [kumo.destination_view(s, d) for d in s["forward_destinations"]],
                                  "confirmation_link_available": False},
                                 self.schema("list-destinations", "output"))
        self.jsonschema.validate(dict(kumo.destination_view(s, pending), confirmation_sent=False),
                                 self.schema("add-destination", "output"))

    def test_rule_fields_of_the_schema_match_the_code(self):
        props = set(self.schema("add-inbound-rule", "input")["properties"])
        self.assertEqual(props, {"domain", "match", "local_part", "action", "destinations", "enabled",
                                 "expires_at", "label", "tenant", "owner"})
        self.assertEqual(self.schema("add-inbound-rule", "input")["properties"]["match"]["enum"], kumo.RULE_MATCHES)
        self.assertEqual(self.schema("add-inbound-rule", "input")["properties"]["action"]["enum"], kumo.RULE_ACTIONS)


if __name__ == "__main__":
    unittest.main()
