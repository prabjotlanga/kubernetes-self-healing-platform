import json
import unittest
from unittest.mock import patch

from healer.demo import scenario
from healer.incidents import incident_report
from healer.report import recording
from scripts.verify import pod_evidence


def capture(fault):
    rows = scenario(fault)["rows"][2:]
    end = next(i for i, r in enumerate(rows) if r["repairs"] and r["phase"] == "Healthy")
    return recording(fault, rows[:end + 1], 22.5)


def replica(fault):
    return {
        "metadata": {"uid": "new-pod"},
        "spec": {"containers": [{"name": "inference", "env": [
            {"name": "MODEL_RELEASE", "value": fault}]}]},
        "status": {"containerStatuses": [{"name": "inference", "ready": False,
                                         "state": {"running": {}}, "restartCount": 0}]},
    }


class IncidentTests(unittest.TestCase):
    def test_probes_and_two_clocks(self):
        text = incident_report({key: capture(key) for key in ("v2-errors", "v2-slow")})
        self.assertIn("HTTP 503 on /predict", text)
        self.assertIn("1118 ms", text)
        self.assertIn("22.5 s from injection", text)
        self.assertIn("15 s from the first qualifying signal", text)
        self.assertEqual(text.count("Verified 2/2"), 2)
        self.assertNotIn("Cooldown", text)

    def test_cooldown_and_transient_failures(self):
        data = capture("v2-errors")
        rows = data["rows"]
        rows[1]["phase"] = "Suspect"
        i = next(i for i, r in enumerate(rows) if r["phase"] == "Repairing")
        rows.insert(i, dict(rows[i], phase="Cooldown", repairs=0))
        for row in rows[i+1:]:
            row["t"] += 6
        text = incident_report({"v2-errors": data})
        self.assertIn("+9 s · First qualifying", text)
        self.assertIn("another 6 s", text)

    def test_legacy_data_cannot_confirm_a_crash(self):
        data = capture("v2-crash")
        for row in data["rows"]:
            row.pop("stalled")
        text = incident_report({"v2-crash": data})
        self.assertIn("lacks pod evidence", text)
        self.assertIn("3 of 3 probes returned HTTP 200 from the old", text)
        self.assertNotIn("CrashLoopBackOff", text)

    def test_crash_requires_matching_container_and_restart(self):
        pod = replica("v2-crash")
        status = pod["status"]["containerStatuses"][0]
        status["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
        self.assertIsNone(pod_evidence(pod, "v2-crash"))
        status["restartCount"] = 2
        data = capture("v2-crash")
        data["pod"] = pod_evidence(pod, "v2-crash")
        self.assertIn("restart count 2", incident_report({"v2-crash": data}))
        status["name"] = "sidecar"
        self.assertIsNone(pod_evidence(pod, "v2-crash"))

    @patch("scripts.verify.kubectl")
    def test_scoped_readiness_evidence(self, kubectl):
        pod = replica("v2-unready")
        kubectl.return_value = json.dumps({"items": [
            {"message": "Readiness probe failed: HTTP probe failed with statuscode: 503"}]})
        data = capture("v2-unready")
        data["pod"] = pod_evidence(pod, "v2-unready")
        self.assertIn("involvedObject.uid=new-pod,reason=Unhealthy", kubectl.call_args.args)
        self.assertEqual(data["pod"], {"kind": "ReadinessProbeFailed", "code": 503})
        self.assertIn("readiness probe returned HTTP 503", incident_report({"v2-unready": data}))
        kubectl.return_value = '{"items":[{"message":"Liveness probe failed: statuscode: 503"}]}'
        self.assertIsNone(pod_evidence(pod, "v2-unready"))
        kubectl.reset_mock()
        self.assertIsNone(pod_evidence(replica("v1"), "v2-unready"))
        pod["metadata"]["deletionTimestamp"] = "now"
        self.assertIsNone(pod_evidence(pod, "v2-unready"))
        kubectl.assert_not_called()

    def test_reject_contradictions_and_unverified_recovery(self):
        for key, value in (("served", "v1"), ("code", 200), ("phase", "Review")):
            data = capture("v2-errors")
            next(r for r in data["rows"] if r["phase"] == "Suspect")[key] = value
            with self.assertRaises(ValueError):
                incident_report({"v2-errors": data})
        data = capture("v2-unready")
        data["pod"] = {"kind": "CrashLoopBackOff", "restarts": 1}
        with self.assertRaises(ValueError):
            incident_report({"v2-unready": data})
        data = capture("v2-slow")
        data["rows"][-2]["ms"] = 501
        with self.assertRaises(ValueError):
            incident_report({"v2-slow": data})
