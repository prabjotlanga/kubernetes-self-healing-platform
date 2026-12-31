"""Inject three releases into our dedicated kind cluster and verify each recovery."""
import json
import subprocess
import time
from pathlib import Path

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
                return last["repairs"]
        time.sleep(2)
    raise SystemExit(f"Recovery timed out. Last observation: {last}")


def main():
    if release() != "v1":
        raise SystemExit("Start from v1 with make restore.")
    env = deployment("healer")["spec"]["template"]["spec"]["containers"][0]["env"]
    if {"name": "APPLY_REPAIRS", "value": "true"} not in env:
        raise SystemExit("Enable automatic repair with make auto first.")
    repairs = wait_healthy()
    for fault in ("v2-errors", "v2-slow", "v2-unready"):
        print(f"Injecting {fault}", flush=True)
        start = time.monotonic()
        kubectl("set", "env", "deployment/inference", "MODEL_RELEASE=" + fault)
        repairs = wait_healthy(repairs + 1)
        print(f"{fault} recovered in {time.monotonic()-start:.1f}s including cooldown", flush=True)


if __name__ == "__main__":
    main()
