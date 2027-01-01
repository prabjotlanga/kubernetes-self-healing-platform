"""Run the same reconciliation loop against Kubernetes or an offline fixture."""
import json
import os
import threading
import time
from collections import deque
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .cluster import Cluster
from .policy import Decision, LIMIT_MS, Policy, inspect

DASHBOARD = Path(__file__).with_name("dashboard.html")


class Controller:
    def __init__(self, cluster, apply=False):
        self.cluster = cluster
        self.policy = Policy(apply)
        self.history = deque(maxlen=120)
        self.repairs = self.errors = self.probes = self.bad = 0
        self.lock = threading.Lock()
        self.first_failure = self.pending = None
        self.recovery_count = self.recovery_sum = self.last_recovery = 0
        self.http_ok = 0

    def observe_recovery(self, phase, identity, patched, now):
        # Only a verified return on the exact generation we patched closes an incident.
        if self.pending and identity is not None:
            expected, start = self.pending
            if identity != expected:
                self.pending = None
            elif phase == "Healthy":
                self.last_recovery = max(0, now - start)
                self.recovery_sum += self.last_recovery
                self.recovery_count += 1
                self.pending = None
        if phase == "Suspect" and self.policy.count == 1:
            self.first_failure = now
        if patched and self.first_failure is not None:
            self.pending = (patched, self.first_failure)
        if phase not in ("Suspect", "Cooldown"):
            self.first_failure = None

    def tick(self, now):
        row = dict(t=int(now), release="—", ready=0, desired=0, ms=None, code=None, served=None)
        identity = patched = None
        try:
            deployment = self.cluster.request()
            meta = deployment["metadata"]
            identity = (meta["uid"], meta["generation"])
            release, _, _, stalled = inspect(deployment)
            row.update(release=release, stalled=stalled,
                       ready=deployment.get("status", {}).get("readyReplicas", 0),
                       desired=deployment["spec"].get("replicas", 1))
            probe = self.cluster.probe()
            row.update(ms=probe.ms, code=probe.code, served=probe.release)
            decision = self.policy.evaluate(deployment, probe, now)
            if decision.patch:
                updated = self.cluster.request(decision.patch)["metadata"]
                patched = (updated["uid"], updated["generation"])
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            self.policy.reset()
            decision = Decision("Error", f"Reconciliation failed · {error}")
        with self.lock:
            self.observe_recovery(decision.phase, identity, patched, now)
            self.repairs += bool(decision.patch)
            self.errors += decision.phase == "Error"
            if row["code"] is not None:
                self.probes += 1
                self.http_ok += probe.code == 200
                self.bad += probe.signal != "ok"
            row.update(phase=decision.phase, detail=decision.detail, repairs=self.repairs)
            self.history.append(row)
        return row

    def snapshot(self):
        with self.lock:
            return dict(rows=list(self.history), limit=LIMIT_MS,
                        mode="Automatic" if self.policy.apply else "Dry run")

    def metrics(self):
        with self.lock:
            row = self.history[-1] if self.history else {}
            values = {
                "repairs_total": self.repairs, "errors_total": self.errors,
                "probes_total": self.probes, "bad_probes_total": self.bad,
                "http_ok_total": self.http_ok,
                "ready_replicas": row.get("ready", 0),
                "desired_replicas": row.get("desired", 0),
                "last_recovery_seconds": self.last_recovery,
                "recovery_seconds_total": self.recovery_sum,
                "verified_recoveries_total": self.recovery_count,
                "healthy": int(row.get("phase") == "Healthy"),
                "probe_duration_seconds": (row.get("ms") or 0) / 1000,
                "last_tick_seconds": row.get("t", 0),
            }
        lines = []
        for name, value in values.items():
            kind = "counter" if name.endswith("_total") else "gauge"
            lines.extend([f"# TYPE healer_{name} {kind}", f"healer_{name} {value}"])
        return "\n".join(lines) + "\n"


def handler(controller):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                self.reply(200, "text/html", DASHBOARD.read_text())
            elif self.path == "/api/status":
                self.reply(200, "application/json", json.dumps(controller.snapshot()))
            elif self.path == "/metrics":
                self.reply(200, "text/plain; version=0.0.4", controller.metrics())
            elif self.path == "/healthz":
                rows = controller.snapshot()["rows"]
                fresh = rows and time.time() - rows[-1]["t"] < 30
                self.reply(200 if fresh else 503, "text/plain", "ok" if fresh else "stale")
            else:
                self.send_error(404)

        def reply(self, status, mime, text):
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    return Handler


def main():
    controller = Controller(Cluster(), apply=os.getenv("APPLY_REPAIRS") == "true")
    server = ThreadingHTTPServer(("", 9090), handler(controller))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        print(json.dumps(controller.tick(time.time())), flush=True)
        time.sleep(3)


if __name__ == "__main__":
    main()
