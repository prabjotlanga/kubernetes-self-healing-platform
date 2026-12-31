"""One reconciliation per observation. No I/O or wall clock in the policy."""
from dataclasses import dataclass
from math import isfinite

STABLE = "v1"
FAULTS = {"v2-errors": "http", "v2-slow": "latency", "v2-unready": "stalled",
          "v2-crash": "stalled"}
OPT_IN = "lab.example.com/auto-repair"
LAST = "lab.example.com/last-repair"
LIMIT_MS = 500
TRIP = 3
CLEAR = 2
COOLDOWN = 60


@dataclass(frozen=True)
class Probe:
    code: int
    ms: int
    release: str

    @property
    def signal(self):
        if not self.code:
            return "unreachable"
        if self.code != 200:
            return "http"
        return "latency" if self.ms > LIMIT_MS else "ok"


@dataclass(frozen=True)
class Decision:
    phase: str
    detail: str
    patch: tuple = ()


def inspect(deployment):
    spec, status = deployment["spec"], deployment.get("status", {})
    desired = spec.get("replicas", 1)
    current = status.get("observedGeneration", 0) >= deployment["metadata"]["generation"]
    complete = current and desired > 0 and all(
        status.get(field, 0) == desired
        for field in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas")
    )
    stalled = current and not complete and any(
        c.get("type") == "Progressing" and c.get("status") == "False"
        and c.get("reason") == "ProgressDeadlineExceeded"
        for c in status.get("conditions", [])
    )
    containers = spec["template"]["spec"]["containers"]
    entries = [
        (env.get("value", ""), f"/spec/template/spec/containers/{i}/env/{j}/value")
        for i, container in enumerate(containers) if container["name"] == "inference"
        for j, env in enumerate(container.get("env", [])) if env["name"] == "MODEL_RELEASE"
    ]
    release, path = entries[0] if len(entries) == 1 else ("unknown", "")
    return release, path, complete, stalled


class Policy:
    def __init__(self, apply=False):
        self.apply = apply
        self.key = None
        self.count = 0

    def reset(self):
        self.key = None
        self.count = 0

    def streak(self, key):
        self.count = self.count + 1 if key == self.key else 1
        self.key = key
        return self.count

    def evaluate(self, deployment, probe, now):
        meta, spec = deployment["metadata"], deployment["spec"]
        annotations = meta.get("annotations", {})
        release, path, complete, stalled = inspect(deployment)
        identity = (meta["uid"], meta["generation"], release)

        if spec.get("paused") or spec.get("replicas", 1) == 0 or meta.get("deletionTimestamp"):
            self.reset()
            return Decision("Paused", "Deployment paused, scaled to zero or terminating")
        if not (complete or stalled):
            self.reset()
            return Decision("Rolling", "Waiting for Kubernetes to finish the rollout")

        signal = "stalled" if stalled else probe.signal
        if not stalled and probe.release != release:
            self.reset()
            return Decision("Review", "No matching response from the target release")
        if signal == "ok":
            n = self.streak((*identity, signal))
            if n < CLEAR:
                return Decision("Verifying", f"{n}/{CLEAR} consecutive good probes")
            return Decision("Healthy", "All replicas available and probes passing")

        if FAULTS.get(release) != signal or (signal == "http" and probe.code != 503):
            self.reset()
            return Decision("Review", "No approved repair for this failure")
        if annotations.get(OPT_IN) != "true":
            self.reset()
            return Decision("Paused", "Automatic repair is disabled on this Deployment")
        n = self.streak((*identity, signal))
        if n < TRIP:
            return Decision("Suspect", f"{signal} failure · {n}/{TRIP} consecutive observations")
        if LAST in annotations:
            try:
                last = float(annotations[LAST])
                if not isfinite(last):
                    raise ValueError
            except (ValueError, TypeError):
                return Decision("Review", "Invalid last-repair annotation")
            if now - last < COOLDOWN:
                return Decision("Cooldown", "Previous repair is still inside the cooldown window")
        if not self.apply:
            return Decision("Dry run", f"Would restore {release} to {STABLE}")

        # An atomic test prevents writing over a concurrent rollout or opt-out.
        patch = (
            {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]},
            {"op": "test", "path": path, "value": release},
            {"op": "replace", "path": path, "value": STABLE},
            {"op": "add", "path": "/metadata/annotations/" + LAST.replace("/", "~1"),
             "value": str(now)},
        )
        self.reset()
        return Decision("Repairing", f"Restoring MODEL_RELEASE from {release} to {STABLE}", patch)
