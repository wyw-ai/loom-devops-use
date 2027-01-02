"""Loopback management API. OIC and operators use separate scoped site grants."""

import hashlib
import socket
import threading
from contextlib import closing, contextmanager, suppress
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from executor.jobs import drain
from manager import catalog, catalog_launch, edge_control, intake, machine, routing, units
from manager.api import call
from manager.maintenance import tick
from manager.state import Grant
from manager.supervision import tick as supervise
from providers import github_app, github_managed
from sdk.contract import Refusal, compact, digest, fields, loads, require
from web import loom_login, sessions
from web.page import render


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_result(self, status, data, mime="application/json", *, cookie=None, location=None, clear_login=False):
        body = data if isinstance(data, bytes) else compact(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime if mime == "application/octet-stream" else mime + "; charset=utf-8")
        if mime == "application/octet-stream" and self.path.startswith("/host-join/"):
            name = "oic" if self.headers.get("Authorization") else "loom-host-install.py"
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("X-Artifact-SHA256", hashlib.sha256(body).hexdigest())
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if location:
            self.send_header("Location", location)
        if clear_login:
            self.send_header("Set-Cookie", loom_login.cookie())
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        # Navigation or a tab close can cancel in-flight status reads.
        with suppress(ConnectionError):
            self.end_headers()
            self.wfile.write(body)

    def do_GET(self):
        if self.path.partition("?")[0] in (loom_login.START, loom_login.CALLBACK):
            return self.login()
        if self.path.startswith("/host-join/"):
            from manager.host_join import package
            if not self.server.connections.acquire(blocking=False):
                return self.send_result(503, {})
            try:
                with closing(self.server.reopen()) as db:
                    blob = package(db, self.path, self.headers)
                return self.send_result(200, blob, "application/octet-stream")
            except (Refusal, ValueError, KeyError, OSError, psycopg.Error):
                return self.send_result(404, {})
            finally:
                self.server.connections.release()
        if self.path.startswith(("/artifacts/", "/downloads/")):
            return self.download()
        if self.path == "/edge/runtime.py":
            return self.send_result(200, edge_control.runtime_source(), "application/octet-stream")
        if self.path == "/health":
            return self.health()
        # Never consume a GitHub code on GET. The page cleans its URL and resumes
        # the same Strict-cookie browser session before the authenticated POST.
        if self.path in ("/", "/?loom_login=failed") or self.path.partition("?")[0] == "/github/callback":
            return self.send_result(200, render().encode("utf-8"), "text/html")
        self.send_result(404, {})

    @contextmanager
    def login_store(self):
        require(self.server.connections.acquire(blocking=False), "manager_busy")
        try:
            with closing(self.server.reopen()) as db:
                yield db
        finally:
            self.server.connections.release()

    def login(self):
        cfg = self.server.loom_login
        if not cfg or self.headers.get("Host", "").lower() != urlsplit(cfg["origin"]).netloc:
            return self.send_result(404, {})
        try:
            if self.path == loom_login.START:
                require(self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"))
                with self.login_store() as db:
                    location, setting = loom_login.begin(db, cfg)
                return self.send_result(303, b"", location=location, cookie=setting)
            path, _, query = self.path.partition("?")
            require(path == loom_login.CALLBACK)
            with self.login_store() as db:
                code, verifier = loom_login.consume(db, cfg, self.headers, query)
            # Never hold a database connection during a network round trip.
            actor, identity = loom_login.exchange(cfg, code, verifier)
            with self.login_store() as db:
                _, setting = sessions.create(db, db.base_site(), self.headers,
                                             cfg["origin"], actor, identity=identity)
            return self.send_result(303, b"", location="/", cookie=setting, clear_login=True)
        except (Refusal, ValueError, TypeError, KeyError, RecursionError,
                HTTPException, OSError, psycopg.Error):
            return self.send_result(303, b"", location="/?loom_login=failed", clear_login=True)

    def download(self):
        from manager.builds import download
        from sdk.manifest import sha
        import shutil
        if not self.server.connections.acquire(blocking=False):
            return self.send_result(503, dict(error="manager_busy"))
        try:
            with closing(self.server.reopen()) as db:
                info, path = download(db, self.path[1:].split("/"),
                                      lambda: sessions.authenticate(db, db.base_site(), self.headers,
                                                                    self.server.loom_login))
        except (Refusal, OSError, ValueError):
            return self.send_result(404, {})
        except psycopg.Error:
            return self.send_result(503, {})
        finally:
            self.server.connections.release()
        try:
            if path.is_symlink() or path.stat().st_size != info["size"] or sha(path) != info["sha256"]:
                return self.send_result(409, dict(error="artifact_corrupt"))
            stream = path.open("rb")
        except OSError:
            return self.send_result(404, {})
        with stream, suppress(ConnectionError):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(info["size"]))
            self.send_header("Content-Disposition", 'attachment; filename="' + info["name"] + '"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Artifact-SHA256", info["sha256"])
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile, 256 * 1024)

    def health(self):
        # Unauthenticated liveness for the host probe. Holding the port and
        # rendering the shell prove less than a readable state store and a
        # live executor thread, which are what the next operation needs.
        worker = getattr(self.server, "worker", None)
        worker_state = (
            "alive" if worker.is_alive() else "stopped"
        ) if worker else "none"
        if not self.server.connections.acquire(blocking=False):
            return self.send_result(503, dict(status="manager_busy"))
        try:
            with closing(self.server.reopen()) as db:
                db.base_site()
                pending = len(db.pending())
        except psycopg.Error:
            return self.send_result(503, dict(status="database_unavailable"))
        except (OSError, ValueError, KeyError, Refusal):
            return self.send_result(503, dict(status="state_unreadable"))
        finally:
            self.server.connections.release()
        return self.send_result(
            200 if worker_state != "stopped" else 503,
            dict(
                status="ok" if worker_state != "stopped" else "degraded",
                release=self.server.release,
                **({"instance": self.server.instance} if hasattr(self.server, "instance") else {}),
                worker=worker_state,
                pending=pending,
            ),
        )

    def do_POST(self):
        if self.path.startswith("/artifacts/"):
            return self.download()
        try:
            require(self.path in ("/v1/call", "/edge/enroll", "/edge/sync",
                                  "/host-join/claim", "/host-join/finish", "/host-join/sync"), "unknown_endpoint")
            n = int(self.headers.get("Content-Length", "0"))
            require(
                0 < n <= 262144
                and self.headers.get_content_type() == "application/json"
            )
            req = loads(self.rfile.read(n))
            if self.path.startswith(("/edge/", "/host-join/")):
                if not self.server.connections.acquire(blocking=False):
                    return self.send_result(503, dict(error="manager_busy"))
                try:
                    with closing(self.server.reopen()) as db:
                        from manager import host_join
                        controller = host_join if self.path.startswith("/host-join/") else edge_control
                        res = controller.callback(db, self.headers, self.path.split("/")[-1], req)
                    if isinstance(res, bytes):
                        return self.send_result(200, res, "application/octet-stream")
                    return self.send_result(200, res)
                finally:
                    self.server.connections.release()
            fields(req, "action input", "request_id")
            linked_status = req["action"] == "official_status"
            github_control = req["action"] in github_app.ACTIONS
            if not self.server.connections.acquire(blocking=False):
                return self.send_result(503, dict(error="manager_busy"))
            try:
                with closing(self.server.reopen()) as db:
                    site = db.base_site()
                    if req["action"] in sessions.ACTIONS:
                        result, cookie = sessions.handle(
                            db, site, self.headers, req["action"], req["input"], self.server.loom_login)
                        return self.send_result(200, result, cookie=cookie)
                    actor = sessions.authenticate(db, site, self.headers, self.server.loom_login)
                    if github_control:
                        require(not self.headers.get("Authorization"), "denied")
                        origin = sessions.origin(self.headers)
                        scope = github_managed.scope(db, site, actor)
                        read_only = scope is None
                        if read_only and req["action"] in ("github_app.check", "github_app.status"):
                            scope = github_managed.read_scope(db, site, actor)
                        session = digest([str(db.site_id), actor, origin, self.headers["X-Loom-Console"]])
                    elif req["action"] in ("github.status", "github.login", "github.logout", "github.poll"):
                        from providers.github_access import account
                        require(self.headers.get("X-Loom-Console") and not self.headers.get("Authorization"), "denied")
                        result = account(actor, req["action"].split(".")[1], req["input"])
                    elif req["action"] == "edge_installer":
                        result = edge_control.installer(db, db.site(), actor, req["input"])
                    elif req["action"] == "replica_terminal":
                        result = units.details(db, actor, req["input"], terminal=True)
                    elif req["action"] in intake.ACTIONS:
                        result = intake.call(db, actor, req["action"], req["input"])
                    elif req["action"] in catalog_launch.ACTIONS:
                        result = catalog_launch.call(db, actor, req["action"], req["input"])
                    elif not linked_status:
                        result = call(
                            db, actor, req["action"], req["input"], req.get("request_id")
                        )
            finally:
                self.server.connections.release()
            if github_control:
                # The same broker handles both replicas. Never hold a DB slot
                # or wake a deployment worker while GitHub answers.
                result = github_app.call(actor, origin, session, req["action"], req["input"], scope=scope, read_only=read_only)
            elif linked_status:
                # Host probes must not hold a database slot or wake the executor.
                if not self.server.probes.acquire(blocking=False):
                    return self.send_result(503, dict(error="manager_busy"))
                try:
                    result = catalog.official_status(site, Grant(site, actor), req["input"])
                finally:
                    self.server.probes.release()
            else:
                self.server.signal.set()
            self.send_result(200, result)
        except Refusal as e:
            self.send_result(
                {"denied": 403, "login_required": 401}.get(e.code, 409), dict(error=e.code, **e.details)
            )
        except (OSError, TypeError, ValueError, KeyError, RecursionError):
            self.send_result(400, dict(error="invalid_request_or_config"))
        except psycopg.Error:
            self.send_result(503, dict(error="database_unavailable"))


class ManagementServer(ThreadingHTTPServer):
    # SO_REUSEADDR on Windows lets a second server bind an active listener.
    # A launcher must fail at bind time, before advertising a different site.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def server_at(db, port, *, bind="127.0.0.1"):
    server = ManagementServer((bind, port), Handler)
    server.loom_login = loom_login.configuration()
    server.reopen = db.reopen
    # The manager runs from <release>/manager; the release label is the parent.
    server.release = Path.cwd().resolve().parent.name
    server.connections = threading.BoundedSemaphore(4)
    server.probes = threading.BoundedSemaphore(4)
    server.signal = threading.Event()
    return server


def serve(db, port, *, server=None, stopping=None, active=lambda: True, coordinate=None):
    server = server or server_at(db, port)
    done = threading.Event()

    # Keep one session for the worker. Web requests use at most four others.
    site = db.base_site()
    executor = None
    if not coordinate and machine.local_environment(site):
        from host.local_executor import LocalExecutor
        executor = LocalExecutor(db, site)
    network_enabled = bool(site.get("network"))
    connector = None
    if site.get("edge_control"):
        connector = threading.Thread(target=edge_control.run, args=(server,done,active),
                                     daemon=True, name="return-gateway")
        connector.start()
    db.close()

    def background():
        while not done.is_set():
            try:
                with closing(server.reopen()) as worker:
                    worker.listen()
                    if executor:
                        executor.connected.set()
                    while not done.is_set():
                        try:
                            if coordinate:
                                if active():
                                    coordinate(worker)
                                worker.wait_for_work(timeout=.25)
                                continue
                            if active():
                                drain(worker, active=active)
                            if active() and not done.is_set():
                                tick(worker, active=active)
                            if active() and not done.is_set():
                                supervise(worker)
                        except Refusal as e:
                            if e.code not in ("executor_busy", "lease_lost"):
                                raise
                        if not server.signal.is_set() and not done.is_set():
                            worker.wait_for_work()
                        server.signal.clear()
            except psycopg.Error:
                if executor:
                    executor.connected.clear()
                # A lost connection also lost its execution lock. Resume only
                # from the committed journal on a fresh, verified connection.
                print("DevOps database unavailable, reconnecting", flush=True)
                server.signal.wait(3)
                server.signal.clear()

    server.worker = threading.Thread(target=background, daemon=True, name="executor")
    server.worker.start()
    if executor:
        monitor = threading.Thread(target=executor.monitor, args=(server.worker, done, active),
                                   daemon=True, name="executor-heartbeat")
        monitor.start()
    print("DevOps listening on 127.0.0.1", server.server_port, flush=True)

    def store_jobs():
        # Independent of the executor: a suite waits on regular child releases.
        from manager.store import tick as store_tick
        while not done.is_set():
            try:
                with closing(server.reopen()) as journal:
                    while not done.is_set():
                        busy = active() and store_tick(journal)
                        done.wait(0.4 if busy else 2)
            except (psycopg.Error, Refusal):
                done.wait(3)

    shop = threading.Thread(target=store_jobs, daemon=True, name="store-installs")
    shop.start()

    def public_probes():
        while not done.is_set():
            try:
                if active():
                    with closing(server.reopen()) as observer:
                        if not coordinate or observer.db.execute(
                            "SELECT 1 FROM loom_devops.coordinator WHERE site_id=%s "
                            "AND instance=%s AND expires_at>clock_timestamp()",
                            (observer.site_id, server.instance),
                        ).fetchone():
                            routing.reconcile(observer)
            except (psycopg.Error, Refusal, ValueError, KeyError, TypeError, OSError):
                print("Public ingress observation unavailable, retrying", flush=True)
            done.wait(5)

    if network_enabled:
        observer = threading.Thread(
            target=public_probes, daemon=True, name="ingress-observer"
        )
        observer.start()
    # A local launcher owns the database. Stop accepting work and wait for the
    # executor's current transaction before allowing that database to exit.
    server.timeout = 0.25
    try:
        if stopping is None:
            server.serve_forever()
            return
        while not stopping():
            server.handle_request()
    finally:
        done.set()
        server.signal.set()
        server.server_close()
        server.worker.join()
        if executor:
            monitor.join(timeout=3)
        shop.join()
        if connector:
            connector.join()
        if network_enabled:
            observer.join()
