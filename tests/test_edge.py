"""HA entrypoint. Exercise real sockets, including requests lost after delivery."""

from contextlib import closing
import json
import socket
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from host.edge import Edge, read_only


class TestEdgeReads(unittest.TestCase):
    def test_docs_are_retryable(self):
        for action in ("docs", "interaction.docs"):
            self.assertTrue(read_only(json.dumps({"action": action, "input": {"query": "Compose"}}).encode()))

    def test_inspect_is_retryable_only_without_update_checks(self):
        cases = (({}, True), ({"updates": False}, True), ({"updates": True}, False))
        for action in ("inspect", "interaction.inspect"):
            for args, retryable in cases:
                with self.subTest(action=action, args=args):
                    request = {"action": action, "input": {"deployment": "demo", **args}}
                    self.assertEqual(read_only(json.dumps(request).encode()), retryable)


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Set-Cookie", "session=test; HttpOnly")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, dict(status="ok", worker=self.server.worker))
        self.reply(200, dict(id=self.server.server_port))

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((body, dict(self.headers)))
        if self.server.outcome == "drop":
            return
        if self.server.outcome == "busy_once":
            self.server.outcome = 200
            return self.reply(503, dict(error="manager_busy"))
        self.reply(self.server.outcome, dict(id=self.server.server_port))


class TestEdge(unittest.TestCase):
    def setUp(self):
        self.a, self.b = self.manager(), self.manager()
        self.pool = self.edge(self.name(self.a) + "," + self.name(self.b))
        self.wait_for(self.pool, 2)

    def serve(self, server):
        thread = threading.Thread(target=server.serve_forever, args=(.02,))
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def manager(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        server.worker = "alive"
        server.outcome = 200
        server.seen = []
        return self.serve(server)

    def edge(self, endpoints):
        return self.serve(Edge(("127.0.0.1", 0), endpoints, interval=.05))

    def wait_for(self, pool, count):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            with pool.lock:
                if len(pool.live) == count:
                    return
            time.sleep(.01)
        self.fail("Health check did not converge")

    @staticmethod
    def name(server):
        return "127.0.0.1:" + str(server.server_port)

    def fetch(self, action="", *, pool=None, path="/", headers=None):
        client = HTTPConnection(*(pool or self.pool).server_address, timeout=5)
        try:
            if action:
                body = json.dumps({"action": action, "input": {}})
                client.request("POST", "/v1/call", body, headers or {})
            else:
                client.request("GET", path)
            reply = client.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            client.close()

    def test_agent_install_and_callbacks_via_cluster(self):
        self.assertEqual(self.fetch(path="/github/callback?code=test&state=test")[0], 200)
        self.assertEqual(self.fetch(path="/github/callback/other")[0], 404)
        self.assertFalse(read_only(b'{"action":"github_app.finish","input":{}}'))
        self.assertEqual(self.fetch(path="/edge/runtime.py")[0], 200)
        for path in ("/edge/enroll", "/edge/sync"):
            with closing(HTTPConnection(*self.pool.server_address, timeout=5)) as client:
                client.request("POST", path, "{}", {"Authorization": "Bearer test"})
                reply = client.getresponse()
                self.assertEqual(reply.status, 200)
                reply.read()
        self.assertEqual([row[1]["Authorization"] for row in self.a.seen + self.b.seen],
                         ["Bearer test", "Bearer test"])

    def test_rotation_stop_and_recovery(self):
        self.assertEqual([self.fetch(path="/health")[1]["X-DevOps-Upstream"] for _ in range(2)],
                         [self.name(self.a), self.name(self.b)])
        self.a.worker = "stopped"
        self.wait_for(self.pool, 1)
        for _ in range(3):
            self.assertEqual(self.fetch()[1]["X-DevOps-Upstream"], self.name(self.b))
        self.a.worker = "alive"
        self.wait_for(self.pool, 2)
        self.assertEqual(self.fetch()[1]["X-DevOps-Upstream"], self.name(self.a))
        self.a.worker = self.b.worker = "stopped"
        self.wait_for(self.pool, 0)
        self.assertEqual(self.fetch()[0], 503)

    def test_read_lost_after_delivery_preserves_browser_identity(self):
        self.a.outcome = "drop"
        headers = {"Host": "site.test", "Origin": "https://site.test", "X-Loom-Console": "tab",
                   "Cookie": "session=s", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}
        status, reply, _ = self.fetch("interaction.inspect", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(reply["Set-Cookie"], "session=test; HttpOnly")
        self.assertEqual(reply["X-DevOps-Upstream"], self.name(self.b))
        self.assertEqual(len(self.a.seen), 1)
        self.assertEqual(self.a.seen, self.b.seen)
        for key, value in headers.items():
            self.assertEqual(self.b.seen[0][1][key], value)

    def test_busy_manager_fails_over_but_rejection_is_final(self):
        self.a.outcome = 503
        self.assertEqual(self.fetch("interaction.get_operation")[0], 200)
        self.a.outcome = 403
        self.wait_for(self.pool, 2)
        self.assertEqual(self.fetch("interaction.history")[0], 200)
        self.assertEqual(self.fetch("interaction.options")[0], 403)
        self.assertEqual(len(self.b.seen), 2)

    def test_short_saturation_during_failover_does_not_discard_last_replica(self):
        self.a.worker = "stopped"
        self.wait_for(self.pool, 1)
        self.b.outcome = "busy_once"
        self.assertEqual(self.fetch("interaction.inspect")[0], 200)
        self.assertEqual(len(self.b.seen), 2)
        self.b.outcome = "busy_once"
        self.assertEqual(self.fetch("interaction.apply")[0], 503)
        self.assertEqual(len(self.b.seen), 3)
        self.assertEqual(self.fetch("interaction.get_operation")[0], 200)

    def test_lost_apply_reply_is_not_replayed(self):
        self.a.outcome = "drop"
        self.assertEqual(self.fetch("interaction.apply")[0], 502)
        self.b.outcome = 503
        self.assertEqual(self.fetch("interaction.preview")[0], 503)
        self.assertEqual(len(self.a.seen), 1)
        self.assertEqual(len(self.b.seen), 1)
        for data in (b'{"action":"interaction.apply","action":"interaction.inspect"}',
                     b'{"action":"browser_login"}', b'{"action":"future_action"}', b'{}', b''):
            self.assertFalse(read_only(data))

    def test_replacement_rechecks_dns_without_resolving_on_client_threads(self):
        lookup = socket.getaddrinfo
        target = self.a

        def resolve(host, port, *args, **kwargs):
            if host == "manager.test":
                host, port = target.server_address
            return lookup(host, port, *args, **kwargs)

        with patch("socket.getaddrinfo", side_effect=resolve):
            pool = self.edge("manager.test:8850")
            self.wait_for(pool, 1)
            self.assertEqual(json.loads(self.fetch(pool=pool)[2])["id"], self.a.server_port)
            target = self.b
            until = time.monotonic() + 4
            while time.monotonic() < until:
                if json.loads(self.fetch(pool=pool)[2])["id"] == self.b.server_port:
                    break
                time.sleep(.02)
            else:
                self.fail("New DNS target never received traffic")
            pool.stop.set()
