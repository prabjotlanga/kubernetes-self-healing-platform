"""A deterministic inference stand-in. The business endpoint can fail while the process is live."""
import json
import os
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RELEASE = os.getenv("MODEL_RELEASE", "v1")


def respond(release, path, sleep=time.sleep):
    if path == "/live":
        return 200, {"alive": True}
    if path == "/ready":
        ready = release != "v2-unready"
        return (200 if ready else 503), {"ready": ready}
    if path != "/predict":
        return 404, {"error": "unknown route"}
    if release == "v2-errors":
        return 503, {"error": "model unavailable"}
    if release == "v2-slow":
        sleep(1.1)
    return 200, {"class": "normal", "score": 0.97}


def process_metrics():
    lines = ["# TYPE inference_cpu_seconds_total counter",
             f"inference_cpu_seconds_total {time.process_time()}"]
    try:
        resident = int(Path("/proc/self/statm").read_text().split()[1])
        lines.extend(["# TYPE inference_resident_bytes gauge",
                      f"inference_resident_bytes {resident * os.sysconf('SC_PAGE_SIZE')}"])
    except (OSError, IndexError, ValueError):
        pass  # No procfs when running the stand-in directly on macOS.
    return ("\n".join(lines) + "\n").encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            code, body, mime = 200, process_metrics(), "text/plain; version=0.0.4"
        else:
            code, data = respond(RELEASE, self.path)
            body, mime = json.dumps(data).encode(), "application/json"
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Model-Release", RELEASE)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if RELEASE == "v2-crash":
        raise SystemExit("Lab fault: model initialization failed")
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
