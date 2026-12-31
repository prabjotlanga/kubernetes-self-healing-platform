import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from healer.controller import Controller
from healer.demo import Fixture, apply_patch, scenario
from healer.policy import FAULTS, LAST, OPT_IN, Policy, Probe
from healer.workload import respond


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.lab = Fixture()
        self.lab.rollout("v2-errors")
        self.lab.set_status("complete")
        self.engine = Controller(self.lab, apply=True)
        self.doc = self.lab.doc
        self.meta = self.doc["metadata"]

    def phases(self, start=100, count=3):
        return [self.engine.tick(t)["phase"] for t in range(start, start + count)]

    def test_all_scenarios_repair_once_and_verify(self):
        for fault in FAULTS:
            with self.subTest(fault=fault):
                rows = scenario(fault)["rows"]
                phases = [r["phase"] for r in rows]
                self.assertEqual(phases.count("Repairing"), 1)
                i = phases.index("Repairing")
                self.assertEqual(phases[i-2:i+4], [
                    "Suspect", "Suspect", "Repairing", "Rolling", "Verifying", "Healthy"])
                self.assertEqual(rows[-1]["release"], "v1")
                self.assertEqual(rows[-1]["repairs"], 1)

    def test_stalled_rollout_can_have_healthy_traffic(self):
        self.lab = Fixture()
        self.engine = Controller(self.lab, apply=True)
        self.doc = self.lab.doc
        self.lab.rollout("v2-unready")
        self.assertEqual(self.lab.probe().code, 200)
        self.assertEqual(self.phases(), ["Rolling"] * 3)
        self.lab.set_status("stalled")
        self.doc["status"]["observedGeneration"] -= 1
        self.assertEqual(self.phases(), ["Rolling"] * 3)
        self.lab.set_status("stalled")
        self.assertEqual(self.phases()[-1], "Repairing")

    def test_bad_probe_streak_resets_on_success(self):
        self.phases(count=2)
        with patch.object(self.lab, "probe", return_value=Probe(200, 12, "v2-errors")):
            self.assertEqual(self.engine.tick(102)["phase"], "Verifying")
        self.assertEqual(self.phases(103), ["Suspect", "Suspect", "Repairing"])

    def test_do_not_combine_different_rollouts(self):
        self.phases(count=2)
        self.meta["generation"] += 1
        self.lab.set_status("complete")
        self.assertEqual(self.phases(102)[0], "Suspect")

    def test_do_not_combine_recreated_deployments(self):
        self.phases(count=2)
        self.meta["uid"] = "replacement"
        self.assertEqual(self.phases(102)[0], "Suspect")

    def test_dry_run_is_default(self):
        self.engine = Controller(self.lab)
        self.assertEqual(self.phases()[-1], "Dry run")
        self.assertEqual(self.lab.env["value"], "v2-errors")
        self.assertNotIn(LAST, self.meta["annotations"])

    def test_cooldown_persists_across_restart(self):
        self.phases()
        self.lab.rollout("v2-slow")
        self.lab.set_status("complete")
        self.engine = Controller(self.lab, apply=True)
        self.assertEqual(self.phases(159)[-1], "Cooldown")
        self.assertEqual(self.engine.tick(162)["phase"], "Repairing")

    def test_bad_cooldown_timestamp_blocks_repair(self):
        for value in ("not-time", "nan", "inf"):
            self.meta["annotations"][LAST] = value
            self.assertEqual(self.phases()[-1], "Review")

    def test_opt_out(self):
        del self.meta["annotations"][OPT_IN]
        self.assertEqual(self.phases(), ["Paused"] * 3)

    def test_operator_states(self):
        self.doc["spec"]["paused"] = True
        self.assertEqual(self.phases(), ["Paused"] * 3)
        self.doc["spec"]["paused"] = False
        self.doc["spec"]["replicas"] = 0
        self.assertEqual(self.phases(), ["Paused"] * 3)
        self.doc["spec"]["replicas"] = 2
        self.meta["deletionTimestamp"] = "now"
        self.assertEqual(self.phases(), ["Paused"] * 3)

    def test_unknown_release_is_never_rewritten(self):
        self.lab.rollout("v3")
        self.lab.set_status("complete")
        with patch.object(self.lab, "probe", return_value=Probe(503, 12, "v3")):
            self.assertEqual(self.phases(), ["Review"] * 3)

    def test_unrelated_failures(self):
        for p in (Probe(0, 3000, ""), Probe(503, 10, "v1"),
                  Probe(500, 10, "v2-errors"), Probe(200, 501, "v2-errors")):
            with patch.object(self.lab, "probe", return_value=p):
                self.assertEqual(self.phases(), ["Review"] * 3)
        self.assertEqual(self.engine.repairs, 0)

    def test_latency_boundary(self):
        self.assertEqual(Probe(200, 500, "v2-slow").signal, "ok")
        self.assertEqual(Probe(200, 501, "v2-slow").signal, "latency")

    def test_patch_targets_only_named_env_and_annotation(self):
        containers = self.doc["spec"]["template"]["spec"]["containers"]
        containers.insert(0, {"name": "sidecar"})
        containers[1]["env"].insert(0, {"name": "LOG_LEVEL", "value": "info"})
        before = deepcopy(self.doc["spec"])
        before["template"]["spec"]["containers"][1]["env"][1]["value"] = "v1"
        self.assertEqual(self.phases()[-1], "Repairing")
        self.assertEqual(self.doc["spec"], before)
        self.assertEqual(self.meta["annotations"][LAST], "102")

    def test_patch_rejects_stale_version_and_release(self):
        policy = Policy(apply=True)
        for t in range(3):
            decision = policy.evaluate(self.doc, self.lab.probe(), t)
        self.assertTrue(decision.patch)
        old = self.meta["resourceVersion"]
        self.meta["resourceVersion"] = "100"
        with self.assertRaises(OSError):
            apply_patch(self.doc, decision.patch)
        self.meta["resourceVersion"] = old
        self.lab.env["value"] = "v3"
        with self.assertRaises(OSError):
            apply_patch(self.doc, decision.patch)
        self.assertEqual(self.lab.env["value"], "v3")

    def test_patch_conflict_is_not_counted_and_resets_streak(self):
        self.phases(count=2)
        with patch.object(self.lab, "request", side_effect=[self.doc, OSError("conflict")]):
            self.assertEqual(self.engine.tick(102)["phase"], "Error")
        self.assertEqual(self.engine.repairs, 0)
        self.assertEqual(self.engine.tick(103)["phase"], "Suspect")
        self.assertIn("healer_errors_total 1\n", self.engine.metrics())

    def test_history_and_counters(self):
        self.phases()
        self.lab.set_status("complete")
        self.phases(start=103, count=130)
        metrics = self.engine.metrics()
        self.assertIn("healer_probes_total 133\n", metrics)
        self.assertIn("healer_bad_probes_total 3\n", metrics)
        self.assertIn("healer_repairs_total 1\n", metrics)
        self.assertIn("healer_healthy 1\n", metrics)
        snapshot = json.loads(json.dumps(self.engine.snapshot()))
        self.assertEqual(len(snapshot["rows"]), 120)

    def test_workload_probe_separation(self):
        self.assertEqual(respond("v2-unready", "/live")[0], 200)
        self.assertEqual(respond("v2-unready", "/ready")[0], 503)
        self.assertEqual(respond("v2-errors", "/ready")[0], 200)
        self.assertEqual(respond("v2-errors", "/predict")[0], 503)
        self.assertEqual(respond("v1", "/missing")[0], 404)
