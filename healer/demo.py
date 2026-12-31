"""Offline replay using synthetic timestamps, simulated Deployment status and real policy code."""
import argparse
import json
from pathlib import Path

from .controller import Controller, DASHBOARD
from .policy import FAULTS, OPT_IN, Probe, STABLE
from .workload import respond


def apply_patch(doc, patch):
    for op in patch:
        node = doc
        keys = op["path"].lstrip("/").split("/")
        for key in keys[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        key = keys[-1].replace("~1", "/")
        if op["op"] == "test":
            if node[key] != op["value"]:
                raise OSError("Resource changed during reconciliation")
        elif op["op"] in ("replace", "add"):
            node[key] = op["value"]
        else:
            raise ValueError("Unsupported patch operation")


class Fixture:
    def __init__(self):
        self.doc = {
            "metadata": {"uid": "fixture", "generation": 0, "resourceVersion": "0",
                         "annotations": {OPT_IN: "true"}},
            "spec": {"replicas": 2, "template": {"spec": {"containers": [
                {"name": "inference", "env": [{"name": "MODEL_RELEASE", "value": STABLE}]}
            ]}}},
        }
        self.env = self.doc["spec"]["template"]["spec"]["containers"][0]["env"][0]
        self.rollout(STABLE)
        self.set_status("complete")

    def rollout(self, release):
        self.env["value"] = release
        meta = self.doc["metadata"]
        meta["generation"] += 1
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)
        self.set_status("rolling")

    def set_status(self, state):
        complete = state == "complete"
        self.doc["status"] = {
            "observedGeneration": self.doc["metadata"]["generation"],
            "replicas": 2 if complete else 3, "updatedReplicas": 2 if complete else 1,
            "readyReplicas": 2, "availableReplicas": 2,
            "conditions": [{"type": "Progressing", "status": "False",
                            "reason": "ProgressDeadlineExceeded"}] if state == "stalled" else [],
        }
        if complete:
            self.serving = self.env["value"]

    def request(self, patch=None):
        if patch:
            apply_patch(self.doc, patch)
            self.rollout(self.env["value"])
        return self.doc

    def probe(self):
        delays = []
        code, _ = respond(self.serving, "/predict", sleep=delays.append)
        return Probe(code, 18 + round(sum(delays) * 1000), self.serving)


def scenario(release):
    lab = Fixture()
    engine = Controller(lab, apply=True)
    for t in range(0, 60, 3):
        if t == 9:
            lab.rollout(release)
        if t == 15 and release != "v2-unready":
            lab.set_status("complete")
        if t == 39 and release == "v2-unready":
            lab.set_status("stalled")
        if engine.repairs and t >= repaired_at + 6:
            lab.set_status("complete")
        row = engine.tick(t)
        if row["phase"] == "Repairing":
            repaired_at = t
    return engine.snapshot()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("recovery-demo.html"))
    args = parser.parse_args()
    scenarios = {release: scenario(release) for release in FAULTS}
    for release, data in scenarios.items():
        print(f"\n{release}  /  simulated time")
        for row in data["rows"]:
            print(f"+{row['t']:02d}s  {row['phase']:10} {row['detail']}")
            if row["phase"] == "Healthy" and row["repairs"]:
                break
        if row["phase"] != "Healthy" or row["repairs"] != 1 or row["release"] != STABLE:
            raise SystemExit(f"Recovery failed for {release}")
    html = DASHBOARD.read_text().replace("/*REPLAY*/null", json.dumps(scenarios).replace("<", "\\u003c"))
    args.output.write_text(html)
    print(f"\nOpen {args.output.resolve()} in a browser for the interactive replay.")


if __name__ == "__main__":
    main()
