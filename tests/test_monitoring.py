import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from healer.controller import Controller
from healer.demo import Fixture
from healer.workload import process_metrics
from scripts.pod_loss import select_victim
from scripts.verify import ROOT


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.engine = Controller(self.fixture, apply=True)

    def trigger(self):
        self.fixture.rollout("v2-errors")
        self.fixture.set_status("complete")
        for t in (10, 13, 16):
            self.engine.tick(t)
        self.fixture.set_status("complete")

    def test_only_verified_repair_counts(self):
        self.trigger()
        self.engine.tick(20)
        self.assertEqual(self.engine.recovery_count, 0)
        self.engine.tick(23)
        self.engine.tick(26)
        metrics = self.engine.metrics()
        self.assertIn("healer_recovery_seconds_total 13\n", metrics)
        self.assertIn("healer_verified_recoveries_total 1\n", metrics)
        self.assertIn("healer_ready_replicas 2\n", metrics)
        self.assertIn("healer_http_ok_total 3\n", metrics)

    def test_intervening_release_has_no_credit(self):
        self.trigger()
        self.fixture.rollout("v1")
        self.fixture.set_status("complete")
        for t in (20, 23):
            self.engine.tick(t)
        self.assertEqual(self.engine.recovery_count, 0)

    def test_slow_200_consumes_budget(self):
        self.fixture.rollout("v2-slow")
        self.fixture.set_status("complete")
        self.engine.tick(10)
        self.assertEqual((self.engine.http_ok, self.engine.bad), (1, 1))

    def test_process_metrics(self):
        with patch("healer.workload.Path.read_text", return_value="999 8 4"):
            self.assertIn(f"inference_resident_bytes {8*os.sysconf('SC_PAGE_SIZE')}".encode(),
                          process_metrics())
        with patch("healer.workload.Path.read_text", side_effect=FileNotFoundError):
            self.assertIn(b"inference_cpu_seconds_total", process_metrics())

    def test_crash_is_a_real_exit(self):
        result = subprocess.run([sys.executable, "-m", "healer.workload"], timeout=5,
                                env=dict(os.environ, MODEL_RELEASE="v2-crash"), capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"model initialization failed", result.stderr)

    def test_dashboard_has_distinct_panels_and_matching_data_source(self):
        doc = json.loads((ROOT / "deploy/monitoring/recovery.json").read_text())
        self.assertEqual(len({p["id"] for p in doc["panels"]}), 12)
        occupied = set()
        for panel in doc["panels"]:
            pos = panel["gridPos"]
            for x in range(pos["x"], pos["x"] + pos["w"]):
                for y in range(pos["y"], pos["y"] + pos["h"]):
                    self.assertLess(x, 24)
                    self.assertNotIn((x, y), occupied)
                    occupied.add((x, y))
            for target in panel["targets"]:
                self.assertEqual(target["datasource"]["uid"], "lab-prometheus")


class PodLossTests(unittest.TestCase):
    def setUp(self):
        self.target = Fixture().doc
        self.target["metadata"].update(name="inference", namespace="healing-lab")
        self.sets = [{"metadata": {"uid": "rs", "ownerReferences": [
            {"controller": True, "kind": "Deployment", "uid": "fixture"}]}}]
        self.pods = [{"metadata": {"name": name, "ownerReferences": [
            {"controller": True, "kind": "ReplicaSet", "uid": "rs"}]},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
            for name in ("inference-a", "inference-b")]

    def test_one_victim_only_on_healthy_baseline(self):
        self.assertEqual(select_victim(self.target, self.sets, self.pods), "inference-a")
        self.pods[0]["status"]["conditions"].clear()
        with self.assertRaises(ValueError):
            select_victim(self.target, self.sets, self.pods)

    def test_refuse_wrong_owner_or_missing_replica(self):
        with self.assertRaises(ValueError):
            select_victim(self.target, [], self.pods)
        with self.assertRaises(ValueError):
            select_victim(self.target, self.sets, self.pods[:1])

    def test_refuse_another_namespace(self):
        self.target["metadata"]["namespace"] = "default"
        with self.assertRaises(ValueError):
            select_victim(self.target, self.sets, self.pods)
