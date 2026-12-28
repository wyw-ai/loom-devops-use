"""Exercise the packaged entry proxy with a loopback substitute for manager.sock."""

from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest

NGINX = shutil.which("nginx")


@unittest.skipUnless(NGINX, "nginx not installed")
class EntryJoin(unittest.TestCase):
    def test_host_join_allowlist_and_sensitive_requests(self):
        seen = []

        class Manager(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                seen.append((self.command, self.path, self.headers.get("Authorization"),
                             self.rfile.read(int(self.headers.get("Content-Length", 0)))))
                self.send_response(200)
                self.send_header("Cache-Control", "public")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            do_POST = do_GET

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root/"logs").mkdir()
        (root/"temp").mkdir()
        backend = ThreadingHTTPServer(("127.0.0.1", 0), Manager)
        thread = Thread(target=backend.serve_forever, args=(.02,))
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(backend.server_close)
        self.addCleanup(backend.shutdown)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        conf = (Path(__file__).resolve().parents[1]/"services/entry/image/default.conf").read_text()
        conf = conf.replace("listen 8080;", f"listen 127.0.0.1:{port};")
        for name in ("manager", "registry"):
            conf = conf.replace(f"unix:/run/loom/{name}.sock:", f"127.0.0.1:{backend.server_port}")
        if os.name == "nt":
            conf = conf.replace("error_log /dev/null;", "error_log nul;")
        (root/"nginx.conf").write_text(
            "daemon off; master_process off; pid logs/nginx.pid; error_log logs/error.log; events {}\n"
            "http { access_log logs/access.log;\n" + conf + "\n}\n")
        process = subprocess.Popen([NGINX, "-p", root.as_posix()+"/", "-c", "nginx.conf"], cwd=root,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.terminate)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail((root/"logs/error.log").read_text())
            try:
                socket.create_connection(("127.0.0.1", port), timeout=.2).close()
                break
            except OSError:
                time.sleep(.04)

        def send(method, path, status):
            with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as client:
                body = b"{}" if method == "POST" else None
                client.request(method, path, body, {"Authorization": "Bearer fixture"})
                res = client.getresponse()
                self.assertEqual(res.status, status, path)
                self.assertEqual(res.getheader("Cache-Control"), "no-store")
                if status == 200:
                    self.assertEqual(res.read(), b"ok")
                    self.assertEqual(seen[-1], (method, path, "Bearer fixture", body or b""))

        prefix = "/host-join/fleet-op-" + "a"*32 + "/"
        ticket = prefix + "_-" + "b"*41
        for path in (ticket, prefix+"linux-amd64", prefix+"windows-amd64", prefix+"darwin-arm64"):
            send("GET", path, 200)
        for verb in ("claim", "finish", "sync"):
            send("POST", "/host-join/"+verb, 200)
        for path in (ticket+"?arg", ticket+"/other", prefix+"x", prefix+"linux%2Damd64",
                     "/host-join/claim", "/host-join/invalid/linux-amd64"):
            send("GET", path, 404)
        for verb, path in (("HEAD", ticket), ("POST", ticket), ("POST", "/host-join/other"),
                           ("POST", "/host-join/claim?x"), ("PUT", "/host-join/sync")):
            send(verb, path, 404)
        self.assertEqual(len(seen), 7)
        backend.shutdown()
        backend.server_close()
        send("GET", ticket, 502)
        for name in ("access.log", "error.log"):
            self.assertNotIn("/host-join/", (root/"logs"/name).read_text())
