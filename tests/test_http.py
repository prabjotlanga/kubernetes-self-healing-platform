import json
import socket
import time
import threading
import unittest
from http.client import HTTPResponse
from unittest.mock import patch

from healer.cluster import Cluster, TARGET
from healer.controller import Controller, handler
from healer.demo import Fixture
from healer.workload import Handler


def get(request_handler, path):
    # Drive the actual HTTP handlers without opening a listening port.
    client, server = socket.socketpair()
    with client, server:
        client.settimeout(2)
        client.sendall(f"GET {path} HTTP/1.0\r\n\r\n".encode())
        server.settimeout(2)
        thread = threading.Thread(target=request_handler, args=(server, ("local", 0), None))
        thread.start()
        response = HTTPResponse(client)
        response.begin()
        body = response.read()
        thread.join(2)
        return response.status, response.headers, body


class HttpTests(unittest.TestCase):
    def test_workload_http(self):
        with patch("healer.workload.RELEASE", "v2-errors"):
            status, headers, body = get(Handler, "/predict")
            self.assertEqual(status, 503)
            self.assertEqual(headers["X-Model-Release"], "v2-errors")
            self.assertIn("error", json.loads(body))

    def test_dashboard_and_health(self):
        engine = Controller(Fixture())
        view = handler(engine)
        self.assertEqual(get(view, "/healthz")[0], 503)
        engine.tick(time.time() - 40)
        self.assertEqual(get(view, "/healthz")[0], 503)
        engine.tick(time.time())
        self.assertEqual(get(view, "/healthz")[0], 200)
        self.assertIn(b"Inference recovery", get(view, "/")[2])
        self.assertIn(b"healer_healthy 1", get(view, "/metrics")[2])
        self.assertEqual(json.loads(get(view, "/api/status")[2])["mode"], "Dry run")
        self.assertEqual(get(view, "/repair")[0], 404)

    @patch("healer.cluster.HTTPConnection")
    def test_unreachable_probe(self, connection):
        connection.return_value.request.side_effect = TimeoutError()
        self.assertEqual(Cluster.probe().signal, "unreachable")
        connection.return_value.close.assert_called_once()

    @patch("healer.cluster.ssl.create_default_context")
    @patch("healer.cluster.HTTPSConnection")
    @patch("healer.cluster.Path.read_text", side_effect=["token-one", "token-two"])
    def test_kubernetes_requests(self, read, connection, context):
        api = Cluster()
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"metadata":{}}'
        api.request()
        conn.request.assert_called_once_with("GET", TARGET, None, {
            "Authorization": "Bearer token-one", "Accept": "application/json"})
        response.status = 409
        with self.assertRaisesRegex(OSError, "409"):
            api.request([{"op": "test"}])
        method, url, data, headers = conn.request.call_args.args
        self.assertEqual((method, url), ("PATCH", TARGET))
        self.assertEqual(json.loads(data), [{"op": "test"}])
        self.assertEqual(headers["Content-Type"], "application/json-patch+json")
        self.assertEqual(headers["Authorization"], "Bearer token-two")
        self.assertEqual(conn.close.call_count, 2)
