import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from healer.demo import scenario
from healer.policy import FAULTS
from healer.report import recording, render, summary


class ReportTests(unittest.TestCase):
    def samples(self, name="v2-errors"):
        rows = scenario(name)["rows"][2:]
        end = next(i for i, r in enumerate(rows) if r["repairs"] and r["phase"] == "Healthy")
        return rows[:end+1]

    def test_recording_is_relative_and_keeps_real_latency(self):
        rows = self.samples("v2-slow")
        for row in rows:
            row["repairs"] += 8
        data = recording("v2-slow", rows, 23.77)
        self.assertEqual(data["rows"][0]["t"], 0)
        self.assertEqual(data["rows"][-1]["repairs"], 1)
        self.assertEqual(data["elapsed"], 23.8)
        self.assertIn("1118 ms", summary({"v2-slow": data}))
        self.assertEqual(rows[-1]["repairs"], 9)

    def test_mismatched_or_incomplete_recordings_are_rejected(self):
        with self.assertRaises(ValueError):
            recording("v2-slow", self.samples(), 18)
        with self.assertRaises(ValueError):
            recording("v2-errors", self.samples()[:-1], 18)
        rows = self.samples()
        rows[-2]["served"] = "other"
        with self.assertRaises(ValueError):
            recording("v2-errors", rows, 18)

    def test_healthy_old_pod_during_failed_rollout(self):
        data = recording("v2-unready", self.samples("v2-unready"), 52)
        repair = next(r for r in data["rows"] if r["phase"] == "Repairing")
        self.assertEqual((repair["served"], repair["release"]), ("v1", "v2-unready"))

    def test_escaped_standalone_report(self):
        data = {name: recording(name, self.samples(name), 30) for name in FAULTS}
        data["v2-errors"]["rows"][0]["detail"] = "</script><script>unexpected()</script>"
        with TemporaryDirectory() as directory:
            output = Path(directory) / "report.html"
            render(data, output)
            html = output.read_text()
            self.assertEqual(html.count("</script>"), 1)
            self.assertNotIn("/*REPLAY*/null", html)
            self.assertIn('"mode": "Recorded"', html)

    def test_missing_scenario_fails_before_writing(self):
        with self.assertRaises(ValueError):
            render({}, "unused")
