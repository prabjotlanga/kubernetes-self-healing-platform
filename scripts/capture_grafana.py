"""Render the disposable lab dashboard as a CI artifact before the cluster goes away."""
import base64
import json
from pathlib import Path
import subprocess
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

root = Path.cwd()
panels = json.loads((root / "deploy/monitoring/recovery.json").read_text())["panels"]
address = "http://127.0.0.1:3000"
forward = subprocess.Popen([
    "kubectl", "--kubeconfig", ".kube/config", "--context", "kind-healing-lab",
    "-n", "healing-lab", "port-forward", "service/grafana", "3000:3000"
])
try:
    for _ in range(30):
        try:
            with urlopen(address + "/api/health", timeout=2) as response:
                if response.status == 200:
                    break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("Grafana port forward did not start")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1640, "height": 1380}, timezone_id="UTC")
        page.goto(address + "/d/healing-lab/inference-reliability?orgId=1&from=now-5m&to=now&theme=dark&kiosk", wait_until="domcontentloaded")
        page.get_by_text("Patches applied", exact=True).first.wait_for(timeout=60000)
        page.get_by_text("Resident memory · ready pods", exact=True).first.wait_for(timeout=30000)
        page.wait_for_function("document.querySelectorAll('canvas').length >= 6",timeout=30000)
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(3500)
        titles = [p["title"] for p in panels if page.get_by_text(p["title"], exact=True).count()]
        print("Rendered panels", titles)
        if len(titles) != len(panels):
            raise RuntimeError("Some Grafana panels were missing")
        print("Dashboard text", page.locator("body").inner_text()[:1500])
        page.screenshot(path="grafana-dashboard.png",animations="disabled",full_page=True)
        # Supply a compact inline preview to clients reading this demo job's text log.
        preview = page.screenshot(type="jpeg",quality=88,animations="disabled",full_page=True)
        data = base64.b64encode(preview).decode()
        for i in range(0,len(data),2048):
            print(f"DashboardPreview {i} {data[i:i+2048]}")
        browser.close()
finally:
    forward.terminate()
    forward.wait(timeout=10)
