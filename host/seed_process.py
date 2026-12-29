"""Operator-pinned Python services for the local Executor.

A trusted profile names the Python script and argument list per unit.
deployment.yaml identifies the same entry point, the HTTP endpoint and
the allocation aliases. Neither a store request nor a manifest alone can
authorize an executable. Only trusted code belongs in this process pool.
"""
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from manager.ingress import path as http_path
from sdk.contract import Refusal, fields, label, loads, require
from sdk.manifest import inside, read_document, snapshot


def _endpoint(doc, unit):
    endpoints = [e for e in doc.get("endpoints", {}).values() if e.get("unit") == unit]
    require(len(endpoints) == 1 and endpoints[0].get("protocol") == "http", "invalid_process_endpoint")
    endpoint = endpoints[0]
    port = endpoint.get("port")
    require(type(port) is int and 1024 <= port <= 65535, "invalid_process_port")
    return port, http_path(endpoint.get("health"))


def validate(row, doc, folder):
    """Check operator approval against a specific application, unit and entry point."""
    units = doc.get("units")
    recipes = row.get("process")
    require(row.get("driver") == "process" and row.get("id") == doc.get("project")
            and isinstance(units, dict) and units and isinstance(recipes, dict)
            and recipes.keys() == units.keys(), "invalid_process_recipe")
    ports = set()
    for unit, config in recipes.items():
        label(unit)
        fields(config, "script", "args bindings")
        item = units[unit]
        script = config["script"]
        require(isinstance(script, str) and script.endswith(".py")
                and item.get("native") == {"file": script}
                and inside(folder, script).is_file(), "invalid_process_script")
        args = config.get("args", [])
        require(isinstance(args, list) and all(
            isinstance(a, str) and "\0" not in a and len(a) <= 4096 for a in args), "invalid_process_args")
        aliases = config.get("bindings", {})
        allocated = {alias for alias, key in item.get("bindings", {}).items()
                     if doc.get("dependencies", {}).get(key, {}).get("allocate")}
        require(isinstance(aliases, dict) and set(aliases) == allocated and all(
            isinstance(var, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}_FILE", var)
            for var in aliases.values()) and len(set(aliases.values())) == len(aliases), "invalid_process_bindings")
        port, _ = _endpoint(doc, unit)
        require(port not in ports, "duplicate_process_port")
        ports.add(port)


def wait_http(child, port, path):
    deadline = time.monotonic() + 10
    while True:
        require(child is None or child.poll() is None, "process_exited")
        try:
            with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
                conn.request("GET", path)
                if 200 <= conn.getresponse().status < 300:
                    require(child is None or child.poll() is None, "process_exited")
                    return
        except (HTTPException, OSError):
            pass
        require(time.monotonic() < deadline, "service_not_ready")
        time.sleep(.15)


def check_available(port):
    """Wait for a prior worker to release its socket, never recycle a foreign listener."""
    deadline = time.monotonic() + 1
    while True:
        with socket.socket() as sock:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return
            except OSError:
                require(time.monotonic() < deadline, "process_port_in_use")
        time.sleep(.08)


class Pool:
    """Own only children created by this executor. Mismatched probes never restart them."""
    def __init__(self):
        self.running = {}

    def stop(self, key):
        record = self.running.pop(key, None)
        if record and record[1].poll() is None:
            proc = record[1]
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if os.name == "nt":
                # A venv launcher can exit before its interpreter releases
                # the log and socket handles.
                check_available(record[0][3])

    def close(self):
        for key in list(self.running):
            self.stop(key)

    def reconcile(self, key, action, data, script, args, env, port, health):
        if action in ("stop", "undeploy"):
            self.stop(key)
            return
        require(action in ("apply", "probe", "start", "restart"), "unsupported_intent")
        previous = self.running.get(key)
        identity = (script, args, env, port, health)
        if action == "restart" or (previous and previous[0] != identity):
            require(action in ("apply", "restart"), "unexpected_artifact")
            self.stop(key)
        if key not in self.running or self.running[key][1].poll() is not None:
            require(action != "probe", "service_not_running")
            # Never report another listener's health after our own bind failed.
            check_available(port)
            child_env = {k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"}}
            child_env.update(env, HOST="127.0.0.1", PORT=str(port), LOOM_DATA_DIR=str(data))
            with (data / "service.log").open("ab") as log:
                proc = subprocess.Popen([sys.executable, "-E", "-s", "-B", str(script), *args],
                                        cwd=data, env=child_env, stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=log)
            self.running[key] = identity, proc
        try:
            wait_http(self.running[key][1], port, health)
        except Exception:
            if action != "probe":
                self.stop(key)
            raise


class Processes:
    def __init__(self, root, cfg, realm, *, profiles=None):
        self.root, self.pool = Path(root), Pool()
        if profiles is None:
            entries = loads(Path(cfg["recipes"]).read_bytes())
            profiles = {label(e["id"]): e for e in entries if e.get("driver") == "process"}
        self.profiles = {app: row for app, row in profiles.items() if row.get("driver") == "process"}

    def close(self):
        self.pool.close()

    def _profile(self, app, source, unit):
        require(app in self.profiles, "unknown_recipe")
        row = self.profiles[app]
        doc = read_document(inside(source, row["manifest"]))
        validate(row, doc, source)
        require(unit in row["process"], "unknown_unit")
        home = self.root.parent / "services" / label(app) / label(unit)
        require(home.resolve() == home, "invalid_path")
        home.mkdir(exist_ok=True, parents=True, mode=0o700)
        return home, doc, row["process"][unit]

    def build(self, app, source, unit):
        home, _, config = self._profile(app, source, unit)
        revision = snapshot(source)
        dest = home / revision
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                output = Path(tmp) / "release"
                shutil.copytree(source, output)
                require(snapshot(output) == revision, "changed_source")
                script = inside(output, config["script"])
                try:
                    compile(script.read_bytes(), script.name, "exec")
                except (ValueError, SyntaxError):
                    raise Refusal("invalid_process_script") from None
                output.rename(dest)
        require(snapshot(inside(home, revision)) == revision, "artifact_changed")
        return revision

    def execute(self, app, source, payload):
        unit, action = payload["unit"], payload["action"]
        home, doc, config = self._profile(app, source, unit)
        key = (app, unit)
        if action in ("stop", "undeploy"):
            self.pool.stop(key)
            return
        revision = payload["artifact"]
        require(re.fullmatch(r"[a-f0-9]{64}", revision), "unexpected_artifact")
        release = inside(home, revision)
        require(snapshot(release) == revision, "artifact_changed")
        env = {}
        for alias, var in config.get("bindings", {}).items():
            kind = doc["units"][unit]["bindings"][alias]
            allocation = payload.get("bindings", {}).get(kind, {}).get("allocation", "")
            file = Path(payload.get("binding_files", {}).get(alias, ""))
            require(re.fullmatch("alloc-[a-f0-9]{24}", allocation)
                    and file == self.root / "allocations" / (allocation + ".url")
                    and file.is_file() and file.resolve() == file, "allocation_missing")
            env[var] = str(file)
        port, health = _endpoint(doc, unit)
        data = home / "data"
        require(data.resolve() == data, "invalid_path")
        data.mkdir(mode=0o700, exist_ok=True)
        args = [a.replace("{port}", str(port)).replace("{data}", str(data)) for a in config.get("args", [])]
        self.pool.reconcile(key, action, data, inside(release, config["script"]), args, env, port, health)
