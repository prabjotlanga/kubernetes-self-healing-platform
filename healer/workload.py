"""A deterministic inference stand-in. The business endpoint can fail while the process is live."""
import json
import os
import time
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


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code, data = respond(RELEASE, self.path)
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Model-Release", RELEASE)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
