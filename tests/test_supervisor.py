"""Exercise the stable ingress against real loopback manager subprocesses."""
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from host import supervisor


FIRST, SECOND, THIRD, INVALID = ("a" * 64, "b" * 64, "e" * 64, "c" * 64)
MANAGER = r"""
import json, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

release, port, folder = sys.argv[1:]
root = Path(folder)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Set-Cookie", "one=1; Secure; HttpOnly; SameSite=Strict")
        self.send_header("Set-Cookie", "two=2; Secure")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            if (root / ("busy-" + release)).exists():
                return self.reply(dict(status="manager_busy"), 503)
            return self.reply(dict(status="ok", release=release, worker="alive"))
        self.reply(dict(version=release))

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        with (root / "posts").open("a") as log:
            print(release, file=log)
        if body == "disconnect":
            return
        if body == "hold":
            deadline = time.monotonic() + 10
            while not (root / "release").exists() and time.monotonic() < deadline:
                time.sleep(.02)
        self.reply(dict(body=body, version=release, headers=dict(self.headers)))

ThreadingHTTPServer(("127.0.0.1", int(port)), Handler).serve_forever()
"""


def wait_for(check):
    end = time.monotonic() + 10
    while not check():
        if time.monotonic() >= end:
            raise AssertionError("timed out waiting for manager")
        time.sleep(.02)


class Supervision(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.unix = hasattr(socket, "AF_UNIX")
        if not self.unix:
            # Windows lacks AF_UNIX. Use a private socketpair for each control
            # request and keep the actual wire handler, manager and HTTP gateway.
            mock = patch.object(supervisor, "_control_socket", return_value=nullcontext())
            mock.start()
            self.addCleanup(mock.stop)
        self.denied = set()
        self.addCleanup(self.shutdown)
        self.start()

    def start(self):
        def command(digest, port):
            if self.unix:
                self.assertTrue((self.root / "control.sock").is_socket())
            if digest in self.denied or digest not in (FIRST, SECOND, THIRD, INVALID):
                raise ValueError("not an approved release")
            name = "wrong" if digest == INVALID else digest
            return [sys.executable, "-I", "-B", "-c", MANAGER, name, str(port), str(self.root)]

        self.host = supervisor.Supervisor(self.root, command, ("127.0.0.1", 0), timeout=1.5)
        self.thread = threading.Thread(target=self.host.run, args=(FIRST,))
        self.thread.start()
        wait_for(lambda: self.host.bind[1] != 0)

    def shutdown(self):
        (self.root / "release").touch()
        self.host.stop()
        self.thread.join(10)
        self.assertFalse(self.thread.is_alive())

    def control(self, action, digest, **extra):
        message = json.dumps(dict(action=action, artifact=digest, **extra)).encode() + b"\n"
        if self.unix:
            client = socket.socket(socket.AF_UNIX)
            client.connect(str(self.root / "control.sock"))
        else:
            client, peer = socket.socketpair()
        with client:
            client.settimeout(8)
            client.sendall(message)
            if not self.unix:
                with peer:
                    supervisor._Control(peer, None, SimpleNamespace(supervisor=self.host))
            with client.makefile("rb") as reader:
                return json.loads(reader.readline())

    def fetch(self, path="/", body=None, headers=None):
        conn = HTTPConnection(*self.host.bind, timeout=10)
        try:
            conn.request("GET" if body is None else "POST", path, body, headers or {})
            res = conn.getresponse()
            data = res.read()
            return res.status, res.headers, json.loads(data) if res.status == 200 else None
        finally:
            conn.close()

    def test_edge_download_and_callbacks_share_the_stable_ingress(self):
        self.assertEqual(self.fetch("/edge/runtime.py")[0], 200)
        self.assertEqual(self.fetch("/github/callback?code=fixture&state=fixture")[0], 200)
        self.assertEqual(self.fetch("/github/callback/extra")[0], 404)
        for path in ("/edge/enroll", "/edge/sync"):
            status, _, item = self.fetch(path, "{}", {"Authorization": "Bearer test"})
            self.assertEqual(status, 200)
            self.assertEqual(item["headers"]["Authorization"], "Bearer test")
        self.assertEqual(self.fetch("/edge/upload", "{}")[0], 404)
        self.assertEqual(self.fetch("/edge/sync")[0], 404)

    def test_headers_and_no_replay(self):
        context = {
            "Host": "console.example:9443", "Origin": "https://console.example:9443",
            "Sec-Fetch-Site": "same-origin", "X-Loom-Console": "session-ref",
            "Cookie": "__Host-loom_devops=session", "Authorization": "Bearer local-test",
            "Content-Type": "application/json",
        }
        status, headers, data = self.fetch("/v1/call", "{}", context)
        self.assertEqual(status, 200)
        self.assertEqual(data["body"], "{}")
        for key, value in context.items():
            self.assertEqual(data["headers"][key], value)
        self.assertEqual(headers.get_all("Set-Cookie"),
                         ["one=1; Secure; HttpOnly; SameSite=Strict", "two=2; Secure"])
        self.assertEqual(self.fetch("/control", "{}")[0], 404)
        self.assertEqual(self.fetch("/v1/call", "disconnect")[0], 502)
        self.assertEqual((self.root / "posts").read_text().splitlines(), [FIRST, FIRST])

    def test_in_flight_request_drains_after_switch(self):
        result = []
        thread = threading.Thread(target=lambda: result.append(self.fetch("/v1/call", "hold")))
        thread.start()
        wait_for(lambda: (self.root / "posts").exists())
        first = self.host._active
        self.assertEqual(self.control("apply", SECOND), dict(ok=True, artifact=SECOND))
        self.assertEqual(self.fetch()[2]["version"], SECOND)
        self.assertEqual(self.fetch("/health")[2]["release"], SECOND)
        self.assertEqual(self.control("probe", FIRST), dict(ok=False, artifact=SECOND))
        self.assertEqual(self.control("apply", THIRD), dict(ok=False, artifact=SECOND))
        self.host._retire_after = 0
        self.host._watch()
        self.assertIsNone(first.process.poll())
        (self.root / "release").touch()
        thread.join(5)
        self.assertEqual(result[0][2]["version"], FIRST)
        wait_for(lambda: first.process.poll() is not None)
        self.assertEqual(self.control("probe", SECOND), dict(ok=True, artifact=SECOND))

    def test_consecutive_switches_and_rollback(self):
        for release in (SECOND, THIRD, SECOND, SECOND):
            self.assertEqual(self.control("apply", release), dict(ok=True, artifact=release))
            self.assertEqual(self.fetch("/health")[2]["release"], release)

    def test_invalid_or_unready_release_cannot_displace_active(self):
        expected = dict(ok=False, artifact=FIRST)
        self.assertEqual(self.control("apply", "../../bad"), expected)
        self.assertEqual(self.control("apply", SECOND, argv=["unexpected"]), expected)
        self.assertEqual(self.control("exec", SECOND), expected)
        self.assertEqual(self.control("apply", "d" * 64), expected)
        self.assertEqual(self.control("apply", INVALID), expected)
        self.assertEqual(self.fetch("/health")[2]["release"], FIRST)
        self.assertEqual((self.root / "active").read_text(), FIRST)

    def test_busy_manager_is_not_replaced(self):
        self.assertTrue(self.control("apply", SECOND)["ok"])
        busy = self.root / ("busy-" + SECOND)
        busy.touch()
        self.assertFalse(self.control("probe", SECOND)["ok"])
        for _ in range(4):
            self.host._watch()
        busy.unlink()
        self.assertEqual(self.fetch("/health")[2]["release"], SECOND)

    def test_failed_pointer_commit_keeps_original_route(self):
        write = supervisor._write

        def fail_active(path, digest):
            if path.name == "active":
                raise OSError("read-only volume")
            write(path, digest)

        with patch.object(supervisor, "_write", side_effect=fail_active):
            self.assertEqual(self.control("apply", SECOND), dict(ok=False, artifact=FIRST))
        self.assertEqual(self.fetch("/health")[2]["release"], FIRST)
        self.assertEqual((self.root / "active").read_text(), FIRST)

    def test_process_failure_and_recovery(self):
        self.assertTrue(self.control("apply", SECOND)["ok"])
        self.host._active.process.kill()
        wait_for(lambda: self.host.current == FIRST)
        self.assertEqual((self.root / "active").read_text(), FIRST)
        self.assertTrue(self.control("apply", SECOND)["ok"])
        self.host._old.process.kill()
        wait_for(lambda: self.host._old is None)
        self.assertEqual(self.fetch()[2]["version"], SECOND)
        self.shutdown()
        self.start()
        self.assertEqual(self.fetch()[2]["version"], SECOND)
        self.shutdown()
        self.denied.add(SECOND)
        self.start()
        self.assertEqual(self.fetch()[2]["version"], FIRST)
        self.assertEqual((self.root / "active").read_text(), FIRST)
