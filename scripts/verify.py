"""Inject approved releases into our dedicated kind cluster and verify each recovery."""
import json
import os
import re
import subprocess
import time
from pathlib import Path

from healer.incidents import incident_report
from healer.policy import FAULTS
from healer.report import recording, render, summary

ROOT = Path(__file__).resolve().parents[1]


def kubectl(*args):
    command = ["kubectl", "--kubeconfig", str(ROOT / ".kube/config"),
               "--context", "kind-healing-lab", "-n", "healing-lab", *args]
    return subprocess.check_output(command, text=True, timeout=20).strip()


def deployment(name):
    return json.loads(kubectl("get", "deployment", name, "-o", "json"))


def release():
    return next(item["value"] for item in deployment("inference")["spec"]["template"]
                ["spec"]["containers"][0]["env"] if item["name"] == "MODEL_RELEASE")


def wait_healthy(repairs=None):
    deadline = time.monotonic() + 150
    last = None
    while time.monotonic() < deadline:
        line = kubectl("logs", "deployment/healer", "--tail=1")
        if line:
            last = json.loads(line)
            if (last["phase"] == "Healthy" and last["release"] == "v1"
                    and last["code"] == 200 and last["ready"] == last["desired"]
                    and (repairs is None or last["repairs"] == repairs) and release() == "v1"):
                return last
        time.sleep(2)
    raise SystemExit(f"Recovery timed out. Last observation: {last}")


def pod_evidence(pod, fault):
    """Keep only the proof for the injected container, never raw logs or events."""
    meta = pod["metadata"]
    if meta.get("deletionTimestamp"):
        return
    containers = pod["spec"]["containers"]
    if not any(c["name"] == "inference" and {"name": "MODEL_RELEASE", "value": fault}
               in c.get("env", []) for c in containers):
        return
    for status in pod.get("status", {}).get("containerStatuses", []):
        if status["name"] != "inference" or status["ready"]:
            continue
        state = status["state"]
        if (fault == "v2-crash" and status["restartCount"] > 0
                and state.get("waiting", {}).get("reason") == "CrashLoopBackOff"):
            return {"kind": "CrashLoopBackOff", "restarts": status["restartCount"]}
        if fault == "v2-unready" and "running" in state:
            events = json.loads(kubectl("get", "events", "--field-selector",
                                        f"involvedObject.uid={meta['uid']},reason=Unhealthy",
                                        "-o", "json"))
            for event in events["items"]:
                message = event.get("message", "")
                if (message.startswith("Readiness probe failed:")
                        and re.search(r"status ?code:? 503\b", message, re.I)):
                    return {"kind": "ReadinessProbeFailed", "code": 503}


def watch_replica(fault):
    deadline = time.monotonic() + 33
    while time.monotonic() < deadline:
        pods = json.loads(kubectl("get", "pods", "-l", "app=inference", "-o", "json"))
        for pod in pods["items"]:
            evidence = pod_evidence(pod, fault)
            if evidence:
                print("Evidence", fault, json.dumps(evidence), flush=True)
                return evidence
        time.sleep(1)
    raise SystemExit(f"Missing pod evidence for {fault} before recovery")


def main():
    if release() != "v1":
        raise SystemExit("Start from v1 with make restore.")
    env = deployment("healer")["spec"]["template"]["spec"]["containers"][0]["env"]
    if {"name": "APPLY_REPAIRS", "value": "true"} not in env:
        raise SystemExit("Enable automatic repair with make auto first.")
    previous = wait_healthy()
    scenarios = {}
    for fault in FAULTS:
        print(f"Injecting {fault}", flush=True)
        start = time.monotonic()
        kubectl("set", "env", "deployment/inference", "MODEL_RELEASE=" + fault)
        evidence = watch_replica(fault) if FAULTS[fault] == "stalled" else None
        result = wait_healthy(previous["repairs"] + 1)
        elapsed = time.monotonic() - start
        logs = kubectl("logs", "deployment/healer", "--tail=120")
        rows = [json.loads(line) for line in logs.splitlines()]
        rows = rows[rows.index(previous):rows.index(result) + 1]
        scenarios[fault] = recording(fault, rows, elapsed)
        if evidence:
            scenarios[fault]["pod"] = evidence
        print(f"{fault} recovered in {elapsed:.1f}s including cooldown", flush=True)
        print("Baseline", fault, scenarios[fault]["baseline"])
        for row in scenarios[fault]["rows"]:
            print("Observation", fault, json.dumps(row))
        previous = result

    render(scenarios, ROOT / "kubernetes-recovery.html")
    (ROOT / "kubernetes-recovery.json").write_text(json.dumps(scenarios, indent=2) + "\n")
    report = incident_report(scenarios)
    (ROOT / "incidents.md").write_text(report, encoding="utf-8")
    print(summary(scenarios))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(summary(scenarios) + "\n" + report)


if __name__ == "__main__":
    main()
