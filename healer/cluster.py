"""Narrow in-cluster API client. No shell, kubeconfig or kubectl dependency."""
import json
import ssl
import time
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from pathlib import Path

from .policy import Probe

SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TARGET = "/apis/apps/v1/namespaces/healing-lab/deployments/inference"



class Cluster:
    def __init__(self):
        self.context = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))

    def request(self, patch=None):
        token = (SERVICE_ACCOUNT / "token").read_text().strip()
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        connection = HTTPSConnection("kubernetes.default.svc", context=self.context, timeout=5)
        try:
            body = None
            if patch:
                headers["Content-Type"] = "application/json-patch+json"
                body = json.dumps(patch)
            connection.request("PATCH" if patch else "GET", TARGET, body, headers)
            result = connection.getresponse()
            if result.status != 200:
                raise OSError(f"Kubernetes API returned HTTP {result.status}")
            return json.loads(result.read())
        finally:
            connection.close()

    @staticmethod
    def probe():
        connection = HTTPConnection("inference.healing-lab.svc", 8080, timeout=3)
        start = time.monotonic()
        try:
            connection.request("GET", "/predict")
            result = connection.getresponse()
            result.read()
            code, release = result.status, result.getheader("X-Model-Release", "")
        except (OSError, HTTPException):
            code, release = 0, ""
        finally:
            connection.close()
        return Probe(code, round((time.monotonic() - start) * 1000), release)
