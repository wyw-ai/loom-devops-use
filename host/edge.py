"""HTTP ingress for multiple replicas of one site. No credentials or persistent state."""

import json
import os
import re
import signal
import threading
import time
from contextlib import suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REQUEST_HEADERS = ("Host", "Origin", "Sec-Fetch-Site", "X-Loom-Console", "Cookie",
                   "Authorization", "Content-Type", "Content-Length")
RESPONSE_HEADERS = ("Content-Type", "Set-Cookie", "Cache-Control",
                    "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy")
FILE_HEADERS = ("Content-Type", "Content-Disposition", "X-Artifact-SHA256", "Cache-Control",
                "X-Content-Type-Options", "Referrer-Policy")
FILE_LABEL = r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,126}"
FILE_PATH = re.compile(rf"/(?:downloads/{FILE_LABEL}|artifacts)/{FILE_LABEL}/{FILE_LABEL}")
# The last component is either a platform or a URL-safe ticket (may start with '-' or '_').
HOST_PACKAGE = re.compile(rf"/host-join/{FILE_LABEL}/[A-Za-z0-9_-]{{1,127}}")
POST_PATHS = ("/v1/call", "/edge/enroll", "/edge/sync",
              "/host-join/claim", "/host-join/finish", "/host-join/sync")
MAX_FILE = 2 << 30  # Same upper bound as executor.packages, independent of the active manager.
READS = {"browser_resume", "discover", "status", "inspect", "options", "get_operation",
         "docs", "interaction.docs",
         "history", "interaction.inspect", "interaction.options", "interaction.get_operation",
         "interaction.history"}


def login_request(path):
    return path == "/api/loom-login/start" or path.partition("?")[0] == "/api/loom-login/callback"


def public_get(path):
    return (path in ("/", "/health", "/edge/runtime.py", "/?loom_login=failed")
            or path.partition("?")[0] == "/github/callback"
            or login_request(path) or file_request("GET", path))


def file_request(method, path):
    if method == "GET" and HOST_PACKAGE.fullmatch(path):
        return True
    return ((method == "GET" or method == "POST" and path.startswith("/artifacts/"))
            and FILE_PATH.fullmatch(path) is not None)


def stream_file(handler, response, upstream=None):
    """Relay a verified file without retaining it or retrying a partial transfer."""
    length = response.getheader("Content-Length", "")
    handler.close_connection = True
    with suppress(OSError, HTTPException):
        if (response.getheader("Transfer-Encoding") is not None
                or not re.fullmatch("[1-9][0-9]{0,9}", length) or int(length) > MAX_FILE
                or response.getheader("Content-Type") != "application/octet-stream"
                or not re.fullmatch("[0-9a-f]{64}", response.getheader("X-Artifact-SHA256", ""))):
            return handler.send_error(502, "Invalid artifact response")
        handler.send_response_only(200)
        if upstream:
            handler.send_header("X-DevOps-Upstream", upstream)
        for key in FILE_HEADERS:
            if key in response.headers:
                handler.send_header(key, response.getheader(key))
        handler.send_header("Content-Length", length)
        handler.end_headers()
        # A broken pipe or truncated upstream must close the transfer, not append
        # an error response or a second replica's bytes to an existing download.
        while block := response.read1(256 * 1024):
            handler.wfile.write(block)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous object")
    return result


def read_only(data):
    # A duplicate action key must never turn a write into a retryable request.
    try:
        req = json.loads(data, object_pairs_hook=_unique)
        if not isinstance(req, dict) or req.get("action") not in READS:
            return False
        if req["action"] in ("inspect", "interaction.inspect"):
            # An update check may fetch and register a release. Give it the
            # normal mutation timeout and never replay it on a second Manager.
            args = req.get("input", {})
            return isinstance(args, dict) and args.get("updates", False) is False
        return True
    except (ValueError, TypeError, RecursionError):
        return False


class Edge(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, upstreams, *, interval=.5):
        names = [name.strip().lower() for name in upstreams.split(",")]
        if len(set(names)) != len(names) or not all(
                re.fullmatch(r"[a-z0-9][a-z0-9._-]*:[0-9]{1,5}", name)
                and 0 < int(name.partition(":")[2]) <= 65535 for name in names):
            raise ValueError("LOOM_UPSTREAMS requires distinct host:port pairs")
        self.names = names
        self.interval = interval
        self.lock = threading.Lock()
        self.live = {}
        self.cursor = 0
        self.stop = threading.Event()
        self.probes = []
        super().__init__(address, Handler)
        for name in names:
            thread = threading.Thread(target=self.probe, args=(name,), daemon=True)
            thread.start()
            self.probes.append(thread)

    def probe(self, name):
        while not self.stop.is_set():
            # DNS may stall or change after container replacement. Clients use
            # only recently verified addresses, without resolving names inline.
            conn = HTTPConnection(name, timeout=1)
            entry = None
            busy = False
            try:
                conn.request("GET", "/health")
                address = conn.sock.getpeername()[:2]
                reply = conn.getresponse()
                status = json.loads(reply.read(8192))
                busy = reply.status == 503 and status == {"status": "manager_busy"}
                if (reply.status == 200 and isinstance(status, dict)
                        and status.get("status") == "ok" and status.get("worker") == "alive"):
                    entry = (address, time.monotonic())
            except (OSError, HTTPException, ValueError, RecursionError):
                pass
            finally:
                conn.close()
            with self.lock:
                if entry:
                    self.live[name] = entry
                # A saturated request pool is not proof of death. Preserve the
                # previous result only at the same IP and only until it expires.
                elif not busy or self.live.get(name, (None,))[0] != address:
                    self.live.pop(name, None)
            self.stop.wait(self.interval)

    def candidates(self):
        with self.lock:
            cutoff = time.monotonic() - (2 * self.interval + 2)
            order = self.names[self.cursor:] + self.names[:self.cursor]
            result = [(n, self.live[n]) for n in order if n in self.live and self.live[n][1] > cutoff]
            if result:
                self.cursor = (self.names.index(result[0][0]) + 1) % len(self.names)
            return result

    def failed(self, name, entry):
        with self.lock:
            if self.live.get(name) == entry:
                self.live.pop(name)

    def server_close(self):
        self.stop.set()
        super().server_close()
        for thread in self.probes:
            thread.join(timeout=1)


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *_):
        pass

    def do_GET(self):
        if not public_get(self.path):
            return self.send_error(404)
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        if ("Transfer-Encoding" in self.headers or not self.headers.get("Host")
                or any(len(self.headers.get_all(k, ())) > 1 for k in REQUEST_HEADERS)):
            return self.send_error(400)
        size = self.headers.get("Content-Length", "0")
        if not re.fullmatch("[0-9]{1,6}", size):
            return self.send_error(400)
        post = self.command == "POST"
        download = file_request(self.command, self.path)
        if not (0 < int(size) <= 262144 if post and not download else int(size) == 0):
            return self.send_error(400)
        body = self.rfile.read(int(size))
        headers = {k: self.headers[k] for k in REQUEST_HEADERS if k in self.headers}
        if len(body) != int(size) or any("\r" in v or "\n" in v for v in headers.values()):
            return self.send_error(400)
        if post and not download and self.path not in POST_PATHS:
            return self.send_error(404)
        # Only the management API uses the action envelope. Never replay a
        # delivered enrollment, finish or heartbeat on another replica.
        # Login GETs create or consume single-use state. A lost response must
        # not repeat an exchange on a second Manager.
        login = not post and login_request(self.path)
        retry = not login and (not post or download or (self.path == "/v1/call" and read_only(body)))
        choices = self.server.candidates()
        busy_retries = 0
        for index, (name, entry) in enumerate(choices):
            conn = HTTPConnection(*entry[0], timeout=1)
            sending = False
            try:
                conn.connect()
                conn.sock.settimeout(3 if retry and not download else 120)
                # Even the first write of a request can partially succeed.
                sending = True
                conn.request(self.command, self.path, body, headers)
                reply = conn.getresponse()
                if download and reply.status == 200:
                    return stream_file(self, reply, name)
                data = reply.read()
            except (OSError, HTTPException):
                self.server.failed(name, entry)
                if sending and not retry:
                    return self.send_error(502, "Unconfirmed delivery")
                continue
            finally:
                conn.close()
            if reply.status in (502, 503, 504):
                busy = reply.status == 503 and data in (b'{"status":"manager_busy"}',
                                                         b'{"error":"manager_busy"}')
                if not busy:
                    self.server.failed(name, entry)
                if retry:
                    if index + 1 < len(choices):
                        continue
                    if busy and busy_retries < 2:
                        busy_retries += 1
                        time.sleep(.04 * busy_retries)
                        choices.extend(self.server.candidates())
                        if index + 1 < len(choices):
                            continue
            with suppress(ConnectionError, TimeoutError):
                self.send_response_only(reply.status)
                self.send_header("X-DevOps-Upstream", name)
                if login and reply.status == 303 and "Location" in reply.headers:
                    self.send_header("Location", reply.getheader("Location"))
                for key in RESPONSE_HEADERS:
                    for value in reply.headers.get_all(key, ()):
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            return
        self.send_error(503, "No ready manager")


if __name__ == "__main__":
    with Edge(("0.0.0.0", 8850), os.environ["LOOM_UPSTREAMS"]) as server:
        server.timeout = .25
        signal.signal(signal.SIGTERM, lambda *_: server.stop.set())
        while not server.stop.is_set():
            server.handle_request()
