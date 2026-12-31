"""Inject approved releases into our dedicated kind cluster and verify each recovery."""
import json
import os
import subprocess
import time
from pathlib import Path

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


def check_crash_loop():
    deadline = time.monotonic() + 33
    while time.monotonic() < deadline:
        pods = json.loads(kubectl("get", "pods", "-l", "app=inference", "-o", "json"))
        for pod in pods["items"]:
            container = pod["spec"]["containers"][0]
            if {"name": "MODEL_RELEASE", "value": "v2-crash"} not in container.get("env", []):
                continue
            for status in pod.get("status", {}).get("containerStatuses", []):
                reason = status["state"].get("waiting", {}).get("reason")
                if reason == "CrashLoopBackOff" and status["restartCount"] > 0:
                    print("Observed CrashLoopBackOff on the new replica.", flush=True)
                    return
        time.sleep(1)
    raise SystemExit("Expected a real startup crash loop before recovery")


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
        if fault == "v2-crash":
            check_crash_loop()
        result = wait_healthy(previous["repairs"] + 1)
        elapsed = time.monotonic() - start
        logs = kubectl("logs", "deployment/healer", "--tail=120")
        rows = [json.loads(line) for line in logs.splitlines()]
        rows = rows[rows.index(previous):rows.index(result) + 1]
        scenarios[fault] = recording(fault, rows, elapsed)
        print(f"{fault} recovered in {elapsed:.1f}s including cooldown", flush=True)
        print("Baseline", fault, scenarios[fault]["baseline"])
        for row in scenarios[fault]["rows"]:
            print("Observation", fault, json.dumps(row))
        previous = result

    render(scenarios, ROOT / "kubernetes-recovery.html")
    (ROOT / "kubernetes-recovery.json").write_text(json.dumps(scenarios, indent=2) + "\n")
    print(summary(scenarios))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(summary(scenarios))


if __name__ == "__main__":
    main()
