"""HA entrypoint. Exercise real sockets, including requests lost after delivery."""

from contextlib import closing, nullcontext
import hashlib
import json
import socket
import threading
import time
import unittest
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

from host.edge import Edge, read_only
from host.supervisor import _Gateway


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
        if self.path.startswith("/api/loom-login/"):
            self.server.seen.append((self.path, dict(self.headers)))
            if self.server.outcome == "drop":
                return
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


class FileBackend(Backend):
    data = bytes(range(256)) * 4097
    sha = hashlib.sha256(data).hexdigest()

    def do_GET(self):
        if self.path == "/health":
            return super().do_GET()
        self.server.seen.append((self.command, self.path, dict(self.headers)))
        if self.path.startswith("/artifacts/") and self.headers.get("X-Loom-Console") != "ref":
            return self.reply(404, {})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(self.server.size))
        self.send_header("Content-Disposition", 'attachment; filename="pie.exe"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Artifact-SHA256", self.sha)
        self.end_headers()
        if self.server.size != len(self.data):
            return
        self.wfile.write(self.data[:1024])
        if not self.path.endswith("/partial.exe") and self.server.resume.wait(6):
            self.wfile.write(self.data[1024:])

    do_POST = do_GET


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

    def download_edge(self):
        self.a.RequestHandlerClass = FileBackend
        self.a.resume = threading.Event()
        self.a.size = len(FileBackend.data)
        slot = SimpleNamespace(port=self.a.server_port)
        host = self.serve(_Gateway(("127.0.0.1", 0), SimpleNamespace(lease=lambda: nullcontext(slot))))
        front = self.edge(self.name(host))
        self.wait_for(front, 1)
        self.addCleanup(self.a.resume.set)
        return front

    def test_streaming_through_edge_and_host(self):
        pool = self.download_edge()
        shared = "/downloads/link-1/rel-1/pie.exe"
        private = "/artifacts/rel-1/pie.exe"
        with closing(HTTPConnection(*pool.server_address, timeout=4)) as client:
            client.request("GET", shared)
            reply = client.getresponse()
            self.assertEqual(reply.status, 200)
            self.assertEqual(reply.getheader("Content-Disposition"), 'attachment; filename="pie.exe"')
            self.assertEqual(reply.getheader("X-Artifact-SHA256"), FileBackend.sha)
            self.assertEqual(reply.getheader("Content-Length"), str(len(FileBackend.data)))
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertEqual(reply.getheader("X-Content-Type-Options"), "nosniff")
            # No hop may wait for the entire file before forwarding the first bytes.
            first = reply.read(1024)
            self.a.resume.set()
            self.assertEqual(first + reply.read(), FileBackend.data)
        self.assertEqual(self.fetch(pool=pool, path=private)[0], 404)
        headers = {"Origin": "https://example.test", "Cookie": "test=session",
                   "Sec-Fetch-Site": "same-origin", "X-Loom-Console": "ref"}
        with closing(HTTPConnection(*pool.server_address, timeout=5)) as client:
            client.request("POST", private, headers=headers)
            reply = client.getresponse()
            self.assertEqual(reply.status, 200)
            self.assertEqual(reply.read(), FileBackend.data)
        method, path, supplied = self.a.seen[-1]
        self.assertEqual((method, path, supplied["Content-Length"]), ("POST", private, "0"))
        self.assertEqual({key: supplied[key] for key in headers}, headers)

    def test_invalid_file_requests_and_truncated_responses(self):
        pool = self.download_edge()
        for path in ("/artifacts/", "/artifacts/../file", "/downloads/link/file",
                     "/downloads/link/rel/file/path", "/downloads/link/rel/file?query"):
            self.assertEqual(self.fetch(pool=pool, path=path)[0], 404)
        for path, body in (("/v1/call", None), ("/artifacts/rel/pie.exe", b"{}"),
                           ("/downloads/link/rel/pie.exe", b"{}")):
            with closing(HTTPConnection(*pool.server_address, timeout=5)) as client:
                client.request("POST", path, body)
                self.assertIn(client.getresponse().status, (400, 404))
        self.assertEqual(self.a.seen, [])
        with self.assertRaises(IncompleteRead):
            self.fetch(pool=pool, path="/downloads/link/rel/partial.exe")
        self.assertEqual(len(self.a.seen), 1)
        self.a.size = (2 << 30) + 1
        self.assertEqual(self.fetch(pool=pool, path="/downloads/link/rel/pie.exe")[0], 502)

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

    def test_lost_login_callback_is_not_replayed(self):
        self.a.outcome = "drop"
        path = "/api/loom-login/callback?code=test&state=test"
        self.assertEqual(self.fetch(path=path)[0], 502)
        self.assertEqual([p for p, _ in self.a.seen], [path])
        self.assertEqual(self.b.seen, [])

    def test_join_paths_are_narrow_and_callbacks_never_replay(self):
        for path in ("/host-join/claim", "/host-join/op/../file", "/host-join/op/t?x",
                     "/host-join/op/%2F", "/host-join//ticket"):
            self.assertEqual(self.fetch(path=path)[0], 404)
        for path in ("/host-join/op/ticket", "/host-join/sync?x", "/host-join/unknown"):
            with closing(HTTPConnection(*self.pool.server_address, timeout=4)) as client:
                client.request("POST", path, "{}")
                self.assertEqual(client.getresponse().status, 404)
        self.a.outcome = "drop"
        with closing(HTTPConnection(*self.pool.server_address, timeout=4)) as client:
            client.request("POST", "/host-join/claim", '{"action":"status"}')
            self.assertEqual(client.getresponse().status, 502)
        self.assertEqual((len(self.a.seen), len(self.b.seen)), (1, 0))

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
