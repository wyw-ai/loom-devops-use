"""Native recipes for compound services with a separately isolated worker.

The executor owns the releases and the long-lived processes. Only content
verified by the local source registry can supply a service implementation.
All process environment variables are drawn from an explicit allowlist.
"""
from contextlib import closing, ExitStack
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler, Request

import yaml

from catalog.build import documentation_files
from host.seed_apps import _copy, _credential, _private, reconcile_oiapp
from host.seed_process import wait_http
from host.seed_renderer import sandbox
from providers.oic import instance_ref
from sdk.contract import Refusal, label, require
from sdk.manifest import inside, sha, snapshot
from start import save

UNITS = {"magpie": ("gateway",), "diagram": ("renderer",), "one": ("lab", "one")}
PERSONAL = "personal"
RENDERERS = Path("/bus/renderers")
MAGPIE = Path("/opt/tools/magpie")
SHELL = Path("/opt/oi/bundle/apps/shell")


def _home(root, app):
    require(app in UNITS, "unknown_recipe")
    path = Path(root).parent / "services" / app
    require(path.resolve() == path, "invalid_data_path")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def oi_profile(root, realm):
    """Reserve a private lab channel. The regular RA never receives this grant."""
    home = _home(root, "one")
    identity = home / "identity"
    if not identity.exists():
        save(identity, dict(realm=realm, ONE_LAB_CLIENT=secrets.token_hex(32),
                            ONE_LAB_ACCESS=secrets.token_hex(32)))
    keys = json.loads(_private(identity))
    require(keys.pop("realm") == realm and set(keys) == {"ONE_LAB_CLIENT", "ONE_LAB_ACCESS"}
            and all(re.fullmatch("[a-f0-9]{64}", v) for v in keys.values())
            and len(set(keys.values())) == 2, "oi_identity_changed")
    return dict(channels={PERSONAL: dict(expected_host_id=PERSONAL, credential_env="ONE_LAB_CLIENT")},
                env=keys, app_config={}, grants=[
                    dict(channel=PERSONAL, app="shell", actions=["exec_command", "write_stdin"],
                         access=dict(credential_env="ONE_LAB_ACCESS")),
                    dict(channel="server", app="diagram-use", actions=["health", "guide", "example", "validate", "render"],
                         access=dict(credential_env="OI_ACCESS"))])


def _env(**extra):
    return dict(PATH=os.environ["PATH"], LANG="C.UTF-8", PYTHONDONTWRITEBYTECODE="1", **extra)


def _release(home, output):
    version = snapshot(output)
    target = home / version
    if target.exists():
        require(snapshot(inside(home, version)) == version, "artifact_changed")
    else:
        output.rename(target)
    return version


def _compile(source, output, home):
    """Build outside the source tree. A release includes its associated source identities."""
    target = home / "target"
    env = _env(HOME=str(home), CARGO_TARGET_DIR=str(target), CARGO_PROFILE_DEV_DEBUG="0",
               CARGO_INCREMENTAL="0", CARGO_NET_RETRY="3")
    for name in ("CARGO_HOME", "RUSTUP_HOME", "SSL_CERT_FILE"):
        if name in os.environ:
            env[name] = os.environ[name]
    with (home / "build.log").open("wb") as log:
        proc = subprocess.run(["cargo", "build", "--locked", "-j", "2", "--bin", "loom-one"],
                              cwd=source, env=env, stdin=subprocess.DEVNULL, stdout=log,
                              stderr=subprocess.STDOUT, timeout=620)
    require(proc.returncode == 0, "native_build_failed")
    shutil.copyfile(inside(target, "debug/loom-one"), output / "loom-one")
    (output / "loom-one").chmod(0o500)
    save(output / "sources.json", {name: snapshot(inside(source.parent, name)) for name in (
        "loom-chat", "3d-scene-use", "memory-use", "loom-one", "loom-core", "loom-oi")})


def _stage_renderer(release):
    """The renderer can read only tool files copied into its bus directory."""
    target = RENDERERS / release.name
    require(RENDERERS.resolve() == RENDERERS and RENDERERS.is_dir(), "sandbox_unavailable")
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=RENDERERS) as tmp:
            folder = Path(tmp) / "bundle"
            _copy(release, folder, ("core", "tools"))
            for item in list(folder.rglob("*")) + [folder]:
                item.chmod(0o755 if item.is_dir() else 0o644)
            folder.rename(target)
    for name in ("core", "tools"):
        # Permission bits can change when the SDK copies a package.
        src = release / name
        dst = inside(inside(RENDERERS, release.name), name)
        snapshot(dst)
        require({p.relative_to(src): sha(p) for p in src.rglob("*") if p.is_file()} ==
                {p.relative_to(dst): sha(p) for p in dst.rglob("*") if p.is_file()}, "artifact_changed")


def _one_urls(root, payload):
    path = Path(payload.get("binding_files", {}).get("chat_storage", ""))
    allocation = payload.get("bindings", {}).get("db", {}).get("allocation", "")
    require(re.fullmatch(r"alloc-[a-f0-9]{24}", allocation) and path == root / "allocations" / (allocation + ".url"),
            "allocation_missing")
    db = _private(path)
    redis = os.environ.get("LOOM_REDIS_URL", "")
    require(db.startswith(("postgresql://", "postgres://"))
            and redis.startswith(("redis://", "rediss://")), "invalid_dependency")
    return db, redis


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Stack:
    def __init__(self, root, cfg, realm, *, profiles=None):
        self.profiles = profiles if profiles is not None else {}
        self.root, self.cfg, self.realm = Path(root), cfg, label(realm)
        self.started = {}

    def build(self, app, source, unit):
        home = _home(self.root, app)
        require(unit in UNITS[app], "unexpected_unit")
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            output = Path(tmp) / "release"
            output.mkdir()
            if app == "magpie":
                inside(source, "deploy/magpie/compose.yaml")
                executable = self._runtime(app)
                require(executable.is_file() and os.access(executable, os.X_OK), "runtime_missing")
                save(output / "runtime.json", dict(executable=sha(executable)))
            elif app == "diagram":
                _copy(source, output / "app", ("core", "tools", "worker.py", "oiapp.py", "app.yaml"))
                output = output / "app"
                manifest = output / "app.yaml"
                doc = yaml.safe_load(manifest.read_text("utf8"))
                require(doc["app"]["code"] == "diagram-use" and doc["runtime"]["command"][-1] == "./worker.py",
                        "wrong_package")
                for name, data in documentation_files(source, doc).items():
                    target = output / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                shutil.copyfile(Path(__file__).with_name("seed_renderer.py"), output / "transport.py")
                doc["runtime"]["command"] = [sys.executable, "-I", "-B", "./transport.py"]
                save(manifest, doc)
            elif unit == "lab":
                require(Path("/bus/shell.sock").is_socket(), "sandbox_unavailable")
                shutil.copyfile(inside(source, "scripts/lab_stdio.py"), output / "lab_stdio.py")
                doc = yaml.safe_load(inside(SHELL, "app.yaml").read_text("utf8"))
                require(doc["app"]["code"] == "shell", "wrong_package")
                doc["runtime"]["command"] = [sys.executable, "-I", "-B", "./lab_stdio.py"]
                save(output / "app.yaml", doc)
            else:
                _compile(source, output, home)
            return _release(home, output)

    def _diagram(self, home, release, action):
        exchange = home / "exchange"
        dest = exchange / "incoming/diagrams"
        settings = dict(exchange_root=str(exchange), host_exchange_root=str(exchange), out_dir=str(dest),
                        app_dir=str(release), work_dir=str(home / "scratch"), image="seed-renderer")
        if action in ("start", "apply"):
            dest.mkdir(exist_ok=True, parents=True)
            _stage_renderer(release)
        reconcile_oiapp(self.cfg, home, release, action, "diagram-use", settings)
        if action not in ("stop", "undeploy"):
            cmd = ["node", "/app/core/archify/bin/archify.mjs", "--help"]
            require(sandbox(release.name, cmd, 10)[0] == 0, "sandbox_unavailable")

    def _runtime(self, app):
        from host import seed_tools
        runtime = self.profiles.get(app, {}).get("runtime")
        return seed_tools.resolve(self.root, runtime) if runtime else MAGPIE

    def _magpie(self, stack, home, release, **_):
        executable = self._runtime("magpie")
        require(json.loads((release / "runtime.json").read_text())["executable"] == sha(executable),
                "artifact_changed")
        token = home / "web.token"
        if not token.exists():
            require(not (home / "cache").exists(), "credential_missing")
            save(token, secrets.token_hex(16))
        key = _private(token)
        require(re.fullmatch("[a-f0-9]{32}", key), "credential_missing")
        base = "127.0.0.1:3430"
        env = _env(HOME=str(home), XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home / "cache"),
                   XDG_STATE_HOME=str(home / "state"), XDG_DATA_HOME=str(home / "data"),
                   MAGPIE_NAME="magpie", MAGPIE_ADDR=base, MAGPIE_WEB_KEY=key,
                   MAGPIE_PUBLIC_URL="http://" + base)
        proc = self._start(stack, home, [executable, "web", "--addr", base, "--no-open"], env)
        def check():
            deadline = time.monotonic() + 12
            while proc.poll() is None:
                try:
                    # Probe the local web service with its own configured page credential.
                    with closing(HTTPConnection(base, timeout=2)) as conn:
                        conn.request("GET", "/", headers={"Cookie": "magpie_web_3430=" + key})
                        if conn.getresponse().status == 200 and proc.poll() is None:
                            return
                except (OSError, HTTPException):
                    pass
                require(time.monotonic() < deadline, "service_not_ready")
                time.sleep(.2)
            raise Refusal("process_exited")
        return check

    @staticmethod
    def _start(stack, home, cmd, env):
        proc = subprocess.Popen(cmd, cwd=home, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(_stop, proc)
        return proc

    def _lab(self, stack, home, release, **_):
        profile = oi_profile(self.root, self.realm)
        settings = json.loads(_private(Path(self.cfg["oi_connection"])))
        url = f"http://127.0.0.1:{self.cfg['ois_port']}"
        require(settings["origin"] == url and settings["realm"] == self.realm, "oi_identity_changed")
        require(Path("/bus/shell.sock").is_socket(), "sandbox_unavailable")
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=home)))
        conf = folder / "oic.yaml"
        save(conf, dict(version=1, state_dir="./runtime", host=dict(id=PERSONAL, name=PERSONAL),
                        channel=dict(id=PERSONAL), ois=dict(url=url, instance_id=settings["instance_id"],
                                                          credential_env="ONE_LAB_CLIENT"),
                        app_config=dict(shell=dict(default_cwd="/project", shell_path="/bin/bash",
                                                  limits=dict(max_concurrent_sessions=2, max_runtime_ms=60000,
                                                              idle_timeout_ms=20000, max_output_tokens=3000)))))
        cmd = [self.cfg["oic_binary"], "--config", conf, "--json"]
        env = _env(HOME=str(folder), ONE_LAB_CLIENT=profile["env"]["ONE_LAB_CLIENT"])
        proc = self._start(stack, folder, [*cmd, "start", "--foreground"], env)
        deadline = time.monotonic() + 20
        while True:
            status = subprocess.run([*cmd, "status"], env=env, cwd=folder, capture_output=True, timeout=8)
            if not status.returncode and json.loads(status.stdout).get("status", {}).get("connected"):
                break
            require(proc.poll() is None and time.monotonic() < deadline, "oic_disconnected")
            time.sleep(.2)
        task = subprocess.run([*cmd, "install", release / "app.yaml", "--run"], env=env, cwd=folder,
                              timeout=45, capture_output=True)
        require(not task.returncode, "sandbox_registration_failed")
        def check():
            require(proc.poll() is None, "oic_disconnected")
            control = Request(url + "/api/v1/exec", json.dumps(dict(
                instance_ref=instance_ref(PERSONAL, PERSONAL, "shell", "shell"),
                expected_source=dict(channel=PERSONAL, app="shell", action="exec_command"),
                action="exec_command", arguments=dict(cmd="pwd", yield_time_ms=2000))).encode(),
                {"Content-Type": "application/json", "Authorization": "Bearer " + profile["env"]["ONE_LAB_ACCESS"],
                 "Loom-Expected-Instance": settings["instance_id"]})
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    with build_opener(ProxyHandler({})).open(control, timeout=8) as response:
                        result = json.load(response)
                    if not result.get("error") and "/project" in str(result.get("result")):
                        return
                except OSError:
                    pass
                time.sleep(.3)
            raise Refusal("sandbox_not_ready")
        return check

    def _one(self, stack, home, release, source, payload):
        require("lab" in self.started, "sandbox_unavailable")
        self.started["lab"][2]()
        for name, expected in json.loads((release / "sources.json").read_text("utf8")).items():
            require(snapshot(inside(source.parent, name)) == expected, "changed_source")
        data = home / "life"
        data.mkdir(mode=0o700, exist_ok=True)
        database, redis = _one_urls(self.root, payload)
        if not (data / "storage.url").exists():
            require(payload["action"] == "apply", "allocation_missing")
            save(data / "storage.url", database)
        require(_private(data / "storage.url") == database, "binding_changed")
        token = _credential(data / "login.token", existing=(data / "one.sqlite").exists())
        ra_token = _credential(data / "ra.token", existing=(data / "ra").exists())
        model = "deepseek-flash"
        require(os.getenv("DEEPSEEK_API_KEY"), "model_connection_required")
        profile = oi_profile(self.root, self.realm)
        identity = profile["env"]["ONE_LAB_ACCESS"]
        tools = [f"{row['app']}.{action}" for row in profile["grants"] if row["channel"] == PERSONAL
                 for action in row["actions"]]
        stream = f"loom:{self.realm}:one:events"
        one = _env(HOME=str(data), ONE_DB=str(data / "one.sqlite"), ONE_LISTEN="127.0.0.1:17840",
                   ONE_TOKEN=token, ONE_ISSUER=self.realm, ONE_CREATOR="local",
                   ONE_RA_OWNER="one", ONE_RA_TOKEN=ra_token, ONE_RA_URL="http://127.0.0.1:17843",
                   ONE_MODEL=model, ONE_AUTONOMY="0", ONE_DAILY_REVIEWS="0", ONE_DAILY_EXTRACTIONS="0",
                   ONE_INITIAL_WAKEUP="0", ONE_WORK_URL=f"http://127.0.0.1:{self.cfg['ois_port']}",
                   ONE_WORK_TOKEN=identity, ONE_LAB_ENABLED="1")
        ra = _env(HOME=str(data), LOOM_HOME=str(data / "ra"), LOOM_BIND="127.0.0.1:17843",
                  LOOM_EVENT_BUS="redis", LOOM_REDIS_URL=redis, LOOM_REDIS_STREAM=stream,
                  DEEPSEEK_API_KEY=os.environ["DEEPSEEK_API_KEY"], LOOM_DEFAULT_MODEL=model,
                  LOOM_AUTH_JSON=json.dumps({ra_token:dict(owner="one")}))
        # The source's own configuration API creates matching tools and tokens.
        # Run it outside Manager with a clean environment and immutable paths.
        chat = dict(LOOM_DATABASE_URL=database, LOOM_EVENT_BUS="redis",
                    LOOM_REDIS_URL=redis, LOOM_REDIS_STREAM=stream)
        helper = Path(__file__).with_name("seed_one_config.py")
        prepared = subprocess.run([sys.executable, "-I", "-B", helper, source, data], cwd=data, env=_env(),
                                  input=json.dumps([one, ra["LOOM_AUTH_JSON"], chat, tools]).encode(),
                                  capture_output=True, timeout=20)
        require(not prepared.returncode, "service_configuration_failed")
        one, settings, services = json.loads(prepared.stdout)
        ra.update(settings)
        catalog = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=data))) / "tools.json"
        save(catalog, ra.pop("LOOM_HOST_TOOLS_JSON"))
        ra["LOOM_HOST_TOOLS_FILE"] = str(catalog)
        roles = [(port, cmd, _env(**env)) for port, (cmd, env) in zip((17842, 17841), services, strict=True)]
        roles.extend([(17843, [self.cfg["ra_binary"]], ra), (17840, [release / "loom-one"], one)])
        processes = {}
        for port, cmd, env in roles:
            proc = self._start(stack, data, cmd, env)
            processes[port] = proc
            wait_http(proc, port, '/health')
        def check():
            require("lab" in self.started, "sandbox_unavailable")
            for port, proc in processes.items():
                wait_http(proc, port, '/health')
            require((data / "one.sqlite").is_file(), "service_not_ready")
        return check

    def _stop(self, unit):
        if unit == "lab" and "one" in self.started:
            raise Refusal("dependency_in_use")
        if unit in self.started:
            self.started.pop(unit)[1].close()

    def close(self):
        for unit in reversed(list(self.started)):
            self._stop(unit)

    def execute(self, app, source, payload):
        home = _home(self.root, app)
        action, unit = payload["action"], payload["unit"]
        require(unit in UNITS[app], "unexpected_unit")
        require(action in ("apply", "start", "probe", "stop", "undeploy"), "unsupported_action")
        revision = payload["artifact"]
        require(re.fullmatch(r"[a-f0-9]{64}", revision), "unexpected_artifact")
        release = inside(home, revision)
        require(snapshot(release) == revision, "artifact_changed")
        if app == "diagram":
            return self._diagram(home, release, action)
        if action in ("stop", "undeploy"):
            self._stop(unit)
            return
        if unit in self.started:
            if self.started[unit][0] == revision:
                self.started[unit][2]()
                return
            require(action == "apply", "unexpected_artifact")
            self._stop(unit)
        require(action != "probe", "service_not_running")
        launch = {"lab": self._lab, "one": self._one, "gateway": self._magpie}[unit]
        with ExitStack() as resources:
            check = launch(resources, home, release, source=source, payload=payload)
            check()
            self.started[unit] = (revision, resources.pop_all(), check)
