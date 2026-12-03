# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later

# The timer's cluster check must not overwrite a newer decision written
# meanwhile by the ExecStartPre check of a restart (store down: local
# throttles), or kumod restarts with a store it cannot reach.

import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "imageroot/pypkg"))
with patch.dict(sys.modules, {"agent": MagicMock()}):
    import kumomta_ns8 as kumo

SHARED = {"mode": "shared", "store": "manual:redis://10.5.4.1:16379", "failures": 0,
          "redis": {"nodes": ["redis://10.5.4.1:16379"], "username": "", "cluster": False},
          "tsa_listen": "", "tsa_publish": [], "tsa_subscribe": []}
LOCAL = dict(SHARED, mode="local", reason="store_unreachable", redis=None, failures=1)


class ClusterCheckRaceTest(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        os.chdir(tempfile.mkdtemp(prefix="kumomta-race-"))
        settings = copy.deepcopy(kumo.DEFAULTS)
        settings.update(copy.deepcopy(kumo.MANAGED_DEFAULTS))
        settings.update({"hostname": "mx.example.net", "cluster_store": "manual",
                         "cluster_redis_nodes": ["redis://10.5.4.1:16379"]})
        kumo.save_settings(settings)
        kumo.write_cluster_state(SHARED)
        for name, value in (("write_config", MagicMock(return_value=(False, False))),
                            ("publish_cluster_record", MagicMock()),
                            ("systemctl", MagicMock(return_value=3))):
            p = patch.object(kumo, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        os.chdir(self.cwd)

    def test_timer_keeps_a_newer_prestart_decision(self):
        def evaluate(settings, fetch=True, immediate=False):
            # While the timer pings the store, a restart's ExecStartPre
            # decides "local" and writes it
            kumo.write_cluster_state(LOCAL)
            # The timer's own hysteresis would still say "shared"
            return dict(SHARED, failures=1)
        with patch.object(kumo, "evaluate_cluster", side_effect=evaluate):
            result = kumo.cluster_check(prestart=False)
        self.assertEqual(result["mode"], "local")
        self.assertEqual(kumo.read_cluster_state()["mode"], "local")
        kumo.write_config.assert_not_called()

    def test_timer_writes_when_nothing_changed_meanwhile(self):
        with patch.object(kumo, "evaluate_cluster", return_value=dict(LOCAL, failures=2)):
            kumo.cluster_check(prestart=False)
        self.assertEqual(kumo.read_cluster_state()["failures"], 2)
        kumo.write_config.assert_called_once()

    def test_prestart_always_writes(self):
        kumo.write_cluster_state(LOCAL)
        with patch.object(kumo, "evaluate_cluster", return_value=SHARED):
            kumo.cluster_check(prestart=True)
        self.assertEqual(kumo.read_cluster_state()["mode"], "shared")


if __name__ == "__main__":
    unittest.main()
