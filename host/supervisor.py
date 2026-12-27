"""Stable, stdlib-only front door for two generations of the local manager."""

import json
import os
import re
import signal
import socket
import socketserver
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable

from host.edge import file_request, stream_file


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid release")
    return value


def _write(path, digest):
    """A torn update must never leave a partially readable release ID."""
    staged = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with staged:
            staged.write(_digest(digest).encode("ascii"))
            staged.flush()
            os.fsync(staged.fileno())
        os.replace(staged.name, path)
    finally:
        Path(staged.name).unlink(missing_ok=True)


@dataclass
class _Slot:
    digest: str
    port: int
    process: subprocess.Popen
    requests: int = 0
    stopping: bool = False

    def healthy(self, *, monitoring=False):
        if self.process.poll() is not None:
            return False
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request("GET", "/health")
            reply = conn.getresponse()
            body = json.loads(reply.read(8192))
            # Exhausting the request pool under load must never switch releases.
            # Only the watchdog may tolerate busy; activation needs positive proof.
            if monitoring and reply.status == 503 and body == {"status": "manager_busy"}:
                return None
            return (reply.status == 200 and isinstance(body, dict)
                    and body.get("release") == self.digest and body.get("status") == "ok"
                    and body.get("worker") == "alive" and self.process.poll() is None)
        except (OSError, HTTPException, ValueError, RecursionError):
            return False
        finally:
            conn.close()

    def stop(self):
        # The manager handles TERM by waiting for its executor's current job.
        if not self.stopping and self.process.poll() is None:
            self.process.terminate()
        self.stopping = True


class _Proxy(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *_):
        pass

    def do_GET(self):
        if (self.path not in ("/", "/health", "/edge/runtime.py")
                and self.path.partition("?")[0] != "/github/callback"
                and not file_request("GET", self.path)):
            return self.send_error(404)
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        # Keep the browser's actual security context. Neither forwarded-* nor
        # hop-by-hop headers are needed by the manager.
        keys = ("Host", "Origin", "Sec-Fetch-Site", "X-Loom-Console", "Cookie",
                "Authorization", "Content-Type", "Content-Length")
        if ("Transfer-Encoding" in self.headers or not self.headers.get("Host")
                or any(len(self.headers.get_all(k, ())) > 1 for k in keys)):
            return self.send_error(400)
        raw_length = self.headers.get("Content-Length", "0")
        if not re.fullmatch("[0-9]{1,6}", raw_length):
            return self.send_error(400)
        length = int(raw_length)
        download = file_request(self.command, self.path)
        if not (0 < length <= 262144 if self.command == "POST" and not download else length == 0):
            return self.send_error(400)
        headers = {k: self.headers[k] for k in keys if k in self.headers}
        with self.server.supervisor.lease() as slot:
            if slot is None:
                return self.send_error(503)
            # Match the local CLI's management call budget (start.exchange).
            conn = HTTPConnection("127.0.0.1", slot.port, timeout=120)
            try:
                body = self.rfile.read(length)
                if len(body) != length:
                    return self.send_error(400)
                # Consume the bounded POST before closing an unknown route so
                # the TCP close cannot reset the client before it reads the 404.
                if self.command == "POST" and not download and self.path not in ("/v1/call", "/edge/enroll", "/edge/sync"):
                    return self.send_error(404)
                # Exactly one attempt, including when a POST loses its response.
                conn.request(self.command, self.path, body, headers)
                response = conn.getresponse()
                if download and response.status == 200:
                    return stream_file(self, response)
                data = response.read()
            except (OSError, HTTPException, ValueError):
                return self.send_error(502)
            finally:
                conn.close()
            with suppress(ConnectionError, TimeoutError):
                self.send_response_only(response.status)
                for name, value in response.getheaders():
                    if name.lower() not in ("connection", "keep-alive", "transfer-encoding", "content-length"):
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)


class _Gateway(ThreadingHTTPServer):
    daemon_threads = False  # server_close waits for the last leased request
    allow_reuse_address = os.name != "nt"

    def __init__(self, bind, supervisor):
        self.supervisor = supervisor
        super().__init__(bind, _Proxy)


class _Control(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        def respond(ok):
            reply = dict(ok=ok, artifact=self.server.supervisor.current)
            self.wfile.write(json.dumps(reply).encode("utf-8") + b"\n")

        try:
            line = self.rfile.readline(256)
            if not line:  # a live-socket check did not send a command
                return
            if not line.endswith(b"\n"):
                return respond(False)
            request = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
            if not isinstance(request, dict):
                return respond(False)
            proof = {}
            if self.server.supervisor.guard and request.get("action") == "apply":
                rid = request.pop("request_id", "")
                epoch = request.pop("epoch", None)
                if (not isinstance(rid, str) or not re.fullmatch("step-[a-f0-9]{64}", rid)
                        or type(epoch) is not int or epoch <= 0):
                    return respond(False)
                proof = dict(request_id=rid, epoch=epoch)
            if set(request) != {"action", "artifact"}:
                return respond(False)
            artifact = _digest(request["artifact"])
        except (ValueError, RecursionError):
            return respond(False)
        self.server.supervisor.control(request["action"], artifact, respond, **proof)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


@contextmanager
def _serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(.05,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def _control_socket(supervisor):
    # This local interface is deliberately never bound to a TCP listener.
    path = supervisor.home / "control.sock"
    if path.is_socket():
        with socket.socket(socket.AF_UNIX) as check:
            try:
                check.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise RuntimeError("supervisor already running")
    server = socketserver.ThreadingUnixStreamServer(str(path), _Control)
    server.supervisor = supervisor
    server.daemon_threads = False
    try:
        path.chmod(0o600)
        with _serving(server):
            yield
    finally:
        path.unlink(missing_ok=True)


class Supervisor:
    def __init__(self, home: Path, command: Callable[[str, int], list],
                 bind=("127.0.0.1", 8850), timeout=45, guard=None):
        self.guard = guard
        self.home = home
        self.command = command
        self.bind = bind
        self.timeout = timeout
        self._done = threading.Event()
        self._change = threading.Lock()
        self._route = threading.Lock()
        self._active = self._old = None
        self._failures = 0

    @property
    def current(self):
        with self._route:
            return self._active.digest if self._active else None

    @contextmanager
    def lease(self):
        # Never hold the routing lock over I/O, including process startup.
        with self._route:
            slot = self._active
            if slot:
                slot.requests += 1
        try:
            yield slot
        finally:
            with self._route:
                if slot:
                    slot.requests -= 1

    def _launch(self, digest):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        # The trusted host resolves and checks the release. The caller can
        # supply a digest only, never a path or an executable.
        argv = self.command(_digest(digest), port)
        slot = _Slot(digest, port, subprocess.Popen(argv, stdin=subprocess.DEVNULL))
        deadline = time.monotonic() + self.timeout
        while slot.process.poll() is None and not self._done.is_set():
            if slot.healthy():
                return slot
            if time.monotonic() >= deadline:
                break
            self._done.wait(.1)
        self._discard(slot, 5)
        raise RuntimeError("manager did not become ready")

    def _discard(self, slot, timeout):
        slot.stop()
        try:
            slot.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            slot.process.kill()
            slot.process.wait()

    def _select(self, candidate):
        # Only the control writer and the watchdog ever change these pointers,
        # serialized by _change. Requests can still use the old route during fsync.
        if self._active and self._active.digest != candidate.digest:
            _write(self.home / "previous", self._active.digest)
        _write(self.home / "active", candidate.digest)
        with self._route:
            self._old, self._active = self._active, candidate
        self._retire_after = time.monotonic() + 3
        self._failures = 0

    def _reap(self, force=False):
        if self._old:
            with self._route:
                if self._old.requests:
                    return
            if force or time.monotonic() >= self._retire_after:
                self._old.stop()
            if force:
                # A rapid second update can overlap normal TERM handling. Allow
                # one manager poll cycle, but never wait on a running job here.
                with suppress(subprocess.TimeoutExpired):
                    self._old.process.wait(timeout=.5)
            if self._old.process.poll() is not None:
                self._old = None

    def _activate(self, digest, gate=nullcontext):
        if self._old and self._old.digest == digest and not self._old.stopping and self._old.healthy():
            with gate():
                self._select(self._old)
            return
        # There are only two slots. Never steal a slot from an in-flight request.
        self._reap(force=True)
        if self._old:
            raise RuntimeError("old manager still draining")
        candidate = self._launch(digest)
        try:
            with gate():
                self._select(candidate)
        except Exception:
            self._discard(candidate, 5)
            raise

    def control(self, action, artifact, respond, **proof):
        if action == "probe":
            with self.lease() as slot:
                ok = slot is not None and slot.digest == artifact and slot.healthy()
                return respond(ok and self.current == artifact)
        if action != "apply" or self._done.is_set():
            return respond(False)
        def gate():
            return self.guard(artifact, **proof) if self.guard else nullcontext()

        # Keep the old process alive until the adapter has received a reply.
        # The watchdog does the drain asynchronously after this lock is released.
        with self._change:
            try:
                if not self._active or self._done.is_set():
                    ok = False
                elif self.current == artifact:
                    ok = self._active.healthy()
                    if ok:
                        with gate():
                            pass
                else:
                    self._activate(_digest(artifact), gate)
                    ok = True
            except Exception:
                # Resolver errors may contain private paths or connection details.
                ok = False
            respond(ok)

    def _read(self, name):
        try:
            return _digest((self.home / name).read_text("ascii").strip())
        except FileNotFoundError:
            return None

    def _boot(self, initial):
        with self._change:
            try:
                self._activate(self._read("active") or initial)
            except Exception:
                previous = self._read("previous")
                if not previous or self._done.is_set():
                    raise
                self._activate(previous)

    def _watch(self):
        if not self._change.acquire(blocking=False):
            return
        try:
            health = self._active.healthy(monitoring=True)
            if health is None:
                self._failures = 0
                return
            if health:
                self._failures = 0
                self._reap()
                return
            self._failures += 1
            if self._active.process.poll() is None and self._failures < 3:
                return
            # Reuse the still-warm old process if possible. After it has drained
            # (or after a restart), revalidate the previous on-disk release.
            try:
                previous = self._read("previous")
            except (OSError, ValueError):
                previous = None
            if previous and previous != self.current:
                try:
                    self._activate(previous)
                    return
                except Exception:
                    pass
            self._activate(self.current)
        except Exception:
            # A bad standby must not take down the ingress or the active process.
            print("Manager recovery pending; retrying", flush=True)
        finally:
            self._change.release()

    def stop(self, *_):
        self._done.set()

    def run(self, initial_digest: str):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        handlers = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, self.stop)
        try:
            try:
                self._boot(initial_digest)
            except RuntimeError:
                if self._done.is_set():
                    return
                raise
            # The executor treats connect() as evidence the host has booted.
            with _control_socket(self), _serving(_Gateway(self.bind, self)) as gateway:
                self.bind = gateway.server_address
                while not self._done.wait(.5):
                    self._watch()
        finally:
            self._done.set()
            for slot in (self._old, self._active):
                if slot:
                    self._discard(slot, self.timeout)
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
