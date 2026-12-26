"""Standalone checks and opt-in real FRPS/FRPC loopback integration.

Run with LOOM_EDGE_FRP_DIR pointing to the local frps and frpc binaries.
"""
import contextlib
import http.client
import http.server
import os
import secrets
import shutil
import socket
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from providers import edge_runtime as rt

HOST = "127.0.0.1"


class Routing(unittest.TestCase):
    def test_exact_hostname_and_path(self):
        wild = dict(host="*.loom.test", path="/")
        exact = dict(host="app.loom.test", path="/api")
        sub = dict(host="app.loom.test", path="/api/stats")
        group = [wild, exact, sub]
        self.assertIs(rt.choose_route(group, "a.loom.test", "/foo"), wild)
        self.assertIs(rt.choose_route(group, "app.loom.test", "/api/stats/1"), sub)
        self.assertIs(rt.choose_route(group, "app.loom.test", "/api/statsx"), exact)
        self.assertIsNone(rt.choose_route(group, "app.loom.test", "/apix"))
        self.assertIsNone(rt.choose_route(group, "a.b.loom.test", "/"))
        self.assertIsNone(rt.choose_route(group, "loom.test", "/"))

    def test_pool(self):
        p = rt.Pool()
        a, b = dict(id="a", weight=1, host=HOST, port=1), dict(id="b", weight=3, host=HOST, port=2)
        route = dict(id="r", backends=[a, b], policy="weighted")
        self.assertEqual(75, sum(p.candidates(route)[0] is b for _ in range(100)))
        route["policy"] = "least_conn"
        p.active["r", "b"] = 2
        self.assertTrue(all(p.candidates(route)[0] is a for _ in range(100)))
        p.unhealthy["r", "a"] = float("inf")
        self.assertEqual(p.candidates(route), [b])

    def test_nonce(self):
        secret = dict(token=secrets.token_hex(16))
        challenge = dict(nonce="test")
        data = rt.frame(secret, challenge)
        self.assertEqual(challenge, rt.unpack(secret, data))
        with self.assertRaises(rt.Invalid):
            rt.unpack(secret, data.replace(b"test", b"bad"))

    def test_bootstrap(self):
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as state:
            args = Namespace(interval=1, manager="http://not-local.invalid", state=state,
                             edge="site", enroll="temporary")
            with self.assertRaises(rt.Invalid):
                rt.bootstrap(args)
            args.manager = "http://127.0.0.1:7800"
            with patch.object(rt, "request", return_value={"token": "persistent"}) as callback:
                identity = rt.bootstrap(args)
                self.assertEqual(identity, rt.bootstrap(args))
                callback.assert_called_once()
                self.assertNotIn(args.enroll, (Path(state) / "identity.json").read_text())
                args.edge = "other"
                with self.assertRaises(rt.Invalid):
                    rt.bootstrap(args)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/ws":
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.end_headers()
            self.wfile.write(self.rfile.read(5))
            return
        payload = self.server.name.encode()
        self.send_response(503 if self.path == "/health" and not self.server.ready else 200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        if isinstance(self.request, tuple):
            data, server = self.request
            server.sendto(b"udp/" + data, self.client_address)
        else:
            data = self.request.recv(20)
            self.request.sendall(b"tcp/" + data)


@unittest.skipUnless(os.environ.get("LOOM_EDGE_FRP_DIR"), "Set LOOM_EDGE_FRP_DIR to run real FRP")
class RealFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.edge = rt.Connector(self.root / "edge", edge=True)
        self.local = rt.Connector(self.root / "env")
        self.addCleanup(self.local.close)
        self.addCleanup(self.edge.close)
        self.used = set()

    def port(self):
        while True:
            with socket.socket() as s, socket.socket(type=socket.SOCK_DGRAM) as u:
                s.bind((HOST, 0))
                p = s.getsockname()[1]
                if p not in self.used:
                    try:
                        u.bind((HOST, p))
                    except OSError:
                        continue
                    self.used.add(p)
                    return p

    def line(self, name):
        return dict(id=name, server=HOST, bind=HOST, token=secrets.token_hex(24),
                    control_port=self.port(), remote_port=self.port(), local_port=self.port())

    def serve(self, name, cls=http.server.ThreadingHTTPServer, handler=Handler):
        server = cls((HOST, 0), handler)
        server.name, server.ready = name, True
        thread = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def converge(self, cfg, ready=True):
        end = time.monotonic() + 14
        while True:
            report = self.edge.apply(cfg)
            local = self.local.apply(cfg)
            self.assertNotEqual(report["status"], "error", report)
            self.assertNotEqual(local["status"], "error", local)
            if report["status"] == "ready" and (local["status"] == "ready" or not ready):
                return
            if time.monotonic() > end:
                self.fail((report, local))
            time.sleep(0.1)

    def fetch(self, port, host="app.loom.test", path="/"):
        conn = http.client.HTTPConnection(HOST, port, timeout=4)
        with contextlib.closing(conn):
            conn.request("GET", path, headers={"Host": host})
            res = conn.getresponse()
            return res.status, res.read()

    def test_http(self):
        apps = [self.serve(n) for n in ("one", "two")]
        upstreams = [dict(host=HOST, port=s.server_port, id=s.name, health="/health") for s in apps]
        line = self.line("one")
        port = self.port()
        rule = dict(id="r", line="one", bind=HOST, port=port, protocol="http",
                    host="app.loom.test", path="/", backends=upstreams)
        cfg = dict(lines=[line], revision=1, routes=[])
        self.converge(cfg)
        cfg.update(revision=2, routes=[rule])
        self.converge(cfg)
        self.assertEqual(self.fetch(port, "wrong.loom.test")[0], 404)
        self.assertEqual(self.fetch(port), (200, b"one"))
        self.assertEqual(self.fetch(port), (200, b"two"))
        report = self.edge.apply(cfg)
        self.assertEqual(len(report["logs"]), 2)
        self.assertEqual(report["routes"][0]["requests"], 2)
        with socket.create_connection((HOST, port), 4) as client:
            client.sendall(b"GET /ws HTTP/1.1\r\nHost: app.loom.test\r\n"
                           b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            headers = client.makefile("rb")
            self.assertIn(b" 101 ", headers.readline())
            while headers.readline() != b"\r\n":
                pass
            client.sendall(b"hello")
            self.assertEqual(headers.read(5), b"hello")
            headers.close()
        apps[1].ready = False
        cfg["revision"] += 1
        self.converge(cfg)
        self.assertEqual([self.fetch(port) for _ in range(3)], [(200, b"one")] * 3)
        bad = dict(cfg, revision=4, routes=[rule, dict(rule, id="collision")])
        self.assertEqual(self.edge.apply(bad)["error"], "duplicate_match")
        self.assertEqual(self.fetch(port), (200, b"one"))
        apps[0].ready = False
        cfg["revision"] += 1
        self.converge(cfg, ready=False)
        self.assertEqual(self.fetch(port)[0], 503)

    def test_stream_and_datagrams(self):
        cfg = dict(revision=1, lines=[], routes=[])
        for proto, cls in (("tcp", socketserver.ThreadingTCPServer), ("udp", socketserver.ThreadingUDPServer)):
            echo = self.serve(proto, cls, Echo)
            cfg["lines"].append(self.line(proto))
            cfg["routes"].append(dict(id=proto, line=proto, protocol=proto, bind=HOST, port=self.port(),
                                      backends=[dict(host=HOST, port=echo.server_address[1])]))
        self.converge(cfg)
        for route, kind in zip(cfg["routes"], [socket.SOCK_STREAM, socket.SOCK_DGRAM]):
            with socket.socket(type=kind) as client:
                client.settimeout(5)
                client.connect((HOST, route["port"]))
                client.sendall(b"hello")
                self.assertEqual(client.recv(128), route["id"].encode() + b"/hello")

    @unittest.skipUnless(shutil.which("openssl"), "requires openssl for an ephemeral test certificate")
    def test_tls_expansion_and_bad_candidate(self):
        certs = self.root / "edge" / "certs"
        certs.mkdir()
        subprocess.run([shutil.which("openssl"), "req", "-x509", "-nodes", "-newkey", "rsa:2048",
                        "-days", "1", "-subj", "/CN=app.loom.test",
                        "-addext", "subjectAltName=DNS:app.loom.test,DNS:other.loom.test",
                        "-keyout", str(certs / "demo.key"), "-out", str(certs / "demo.crt")],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port = self.port()
        app = self.serve("secure")
        rule = dict(id="one", line="secure", bind=HOST, port=port, protocol="https",
                    cert="demo", host="app.loom.test", backends=[dict(host=HOST, port=app.server_port)])
        cfg = dict(revision="r1", lines=[self.line("secure")], routes=[rule])
        self.converge(cfg)
        ctx = ssl.create_default_context(cafile=str(certs / "demo.crt"))

        def request(name, host):
            with socket.create_connection((HOST, port), timeout=5) as client:
                with ctx.wrap_socket(client, server_hostname=name) as tls:
                    tls.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                    with tls.makefile("rb") as response:
                        return response.read()

        self.assertTrue(request("app.loom.test", "app.loom.test").endswith(b"secure"))
        new = dict(rule, id="two", host="other.loom.test")
        invalid = dict(cfg, revision="blocked", routes=[rule, dict(new, cert="missing")])
        self.assertEqual(self.edge.apply(invalid)["status"], "error")
        self.assertTrue(request("app.loom.test", "app.loom.test").endswith(b"secure"))
        self.converge(dict(cfg, revision="r2", routes=[rule, new]))
        self.assertTrue(request("other.loom.test", "other.loom.test").endswith(b"secure"))
        self.assertIn(b"HTTP/1.1 400", request("app.loom.test", "other.loom.test"))


if __name__ == "__main__":
    unittest.main()
