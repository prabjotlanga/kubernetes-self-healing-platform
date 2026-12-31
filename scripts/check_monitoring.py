"""Exercise the provisioned Grafana dashboard and its Prometheus data source."""
import json
import os
import time
from urllib.parse import urlencode

from healer.policy import FAULTS
from .verify import ROOT, kubectl

PROXY = "/api/v1/namespaces/healing-lab/services/grafana:http/proxy/api"
PROM = PROXY + "/datasources/proxy/uid/lab-prometheus/api/v1/query"


def get(path):
    return json.loads(kubectl("get", "--raw", path))


def query(expression):
    values = get(PROM + "?" + urlencode({"query": expression}))["data"]["result"]
    return [float(item["value"][1]) for item in values]


def main():
    print(kubectl("exec", "deployment/prometheus", "--", "/bin/promtool", "check",
                  "config", "/etc/prometheus/prometheus.yml"))
    expected = json.loads((ROOT / "deploy/monitoring/recovery.json").read_text())
    dashboard = get(PROXY + "/dashboards/uid/healing-lab")["dashboard"]
    if [p["title"] for p in dashboard["panels"]] != [p["title"] for p in expected["panels"]]:
        raise SystemExit("Grafana returned a different dashboard")
    for panel in expected["panels"]:
        for target in panel["targets"]:
            if not query(target["expr"]):
                raise SystemExit(f"No data for {panel['title']} / {target['legendFormat']}")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if (query('up{job="healer"}') == [1] and query("healer_healthy") == [1]
                and query("healer_verified_recoveries_total") == [len(FAULTS)]
                and query("healer_repairs_total") == [len(FAULTS)]
                and query("max_over_time(kube_pod_container_status_restarts_total"
                          '{container="inference"}[10m]) > 0')):
            break
        time.sleep(3)
    else:
        raise SystemExit("Grafana did not report all repairs, recovery and restart evidence")
    mean = query("healer_recovery_seconds_total / healer_verified_recoveries_total")[0]
    message = (f"### Grafana and Prometheus\n\nValidated all **{len(expected['panels'])} panels** "
               f"against live data, including container restarts and **{len(FAULTS)} verified "
               f"repairs**. Mean time from detection to verification was **{mean:.1f} s**.\n")
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            output.write(message)


if __name__ == "__main__":
    main()
