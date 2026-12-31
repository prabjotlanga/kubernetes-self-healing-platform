"""Verify the optional monitoring stack against the running lab."""
import json
import subprocess
import time
from urllib.parse import urlencode

from .verify import kubectl


def query(pod, expression):
    endpoint = f"/api/v1/namespaces/healing-lab/pods/{pod}:9090/proxy/api/v1/query"
    result = json.loads(kubectl("get", "--raw", endpoint + "?" + urlencode({"query": expression})))
    values = result["data"]["result"]
    return float(values[0]["value"][1]) if values else None


def main():
    pod = kubectl("get", "pods", "-l", "app=prometheus", "-o", "jsonpath={.items[0].metadata.name}")
    print(kubectl("exec", pod, "--", "/bin/promtool", "check", "config",
                  "/etc/prometheus/prometheus.yml"))
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if (query(pod, 'up{job="healer"}') == 1
                    and query(pod, "healer_healthy") == 1
                    and (query(pod, "healer_repairs_total") or 0) >= 3):
                print("Prometheus scraped the healthy controller and all three repairs.")
                return
        except subprocess.CalledProcessError:
            pass  # Prometheus can still be starting when its pod first becomes Ready.
        time.sleep(3)
    raise SystemExit("Prometheus did not report the expected controller metrics")


if __name__ == "__main__":
    main()
