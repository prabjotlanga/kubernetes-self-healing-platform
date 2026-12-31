"""Remove one healthy demo pod, sample its Service and verify native replacement."""
import json
import os
import time

from healer.policy import OPT_IN, inspect
from .verify import deployment, kubectl, wait_healthy


def active_pods():
    data = json.loads(kubectl("get", "pods", "-l", "app=inference", "-o", "json"))
    return [p for p in data["items"] if not p["metadata"].get("deletionTimestamp")]


def ready(pod):
    return any(c["type"] == "Ready" and c["status"] == "True"
               for c in pod["status"].get("conditions", []))


def owner(obj, kind):
    return next((o["uid"] for o in obj["metadata"].get("ownerReferences", [])
                 if o["kind"] == kind and o.get("controller")), None)


def select_victim(target, replicasets, pods):
    release, _, complete, _ = inspect(target)
    meta = target["metadata"]
    if (meta["name"] != "inference" or meta["namespace"] != "healing-lab" or
            meta.get("annotations", {}).get(OPT_IN) != "true" or meta.get("deletionTimestamp")
            or target["spec"].get("paused") or target["spec"]["replicas"] != 2
            or not complete or release != "v1"):
        raise ValueError("Require the healthy, opted-in, two-replica v1 lab Deployment")
    owned = {rs["metadata"]["uid"] for rs in replicasets if owner(rs, "Deployment") == meta["uid"]}
    if len(pods) != 2 or any(not ready(p) or owner(p, "ReplicaSet") not in owned for p in pods):
        raise ValueError("Expected two ready pods belonging to the lab Deployment")
    return pods[0]["metadata"]["name"]


def sample():
    # Probe the Service from inside the cluster using an independent client.
    result = kubectl("exec", "deployment/healer", "--", "python", "-c",
                     "from healer.cluster import Cluster; p=Cluster.probe(); print(p.code,p.release)")
    return result == "200 v1"


def main():
    baseline = wait_healthy()
    sets = json.loads(kubectl("get", "replicasets", "-l", "app=inference", "-o", "json"))
    before = active_pods()
    victim = select_victim(deployment("inference"), sets["items"], before)
    identities = {p["metadata"]["uid"] for p in before}
    survivor = next(p["metadata"]["uid"] for p in before if p["metadata"]["name"] != victim)
    if not sample():
        raise SystemExit("The Service failed the baseline probe. No change made.")
    start = time.monotonic()
    kubectl("delete", "pod", victim, "--wait=false")
    samples = []
    replacement_time = None
    while time.monotonic() - start < 60:
        samples.append(sample())
        pods = active_pods()
        ids = {p["metadata"]["uid"] for p in pods}
        if survivor not in ids:
            raise SystemExit("The second pod changed during the experiment")
        if len(ids) == 2 and len(ids - identities) == 1 and all(map(ready, pods)):
            replacement_time = replacement_time or time.monotonic() - start
            if len(samples) >= 10:
                break
        time.sleep(0.2)
    else:
        raise SystemExit("A distinct replacement pod did not become ready in time")
    result = wait_healthy()
    if result["repairs"] != baseline["repairs"] or not all(samples):
        raise SystemExit(f"Service or repair check failed. Good samples {sum(samples)}/{len(samples)}")
    message = (f"### Single pod loss\n\nKubernetes restored two ready pods in "
               f"**{replacement_time:.1f} s**. **{len(samples)}/{len(samples)}** sampled requests "
               "returned HTTP 200 from v1. The other pod survived and the controller made no patch.\n")
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(message)


if __name__ == "__main__":
    main()
