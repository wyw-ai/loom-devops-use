"""Local build recipes for verified sources in a standard OI environment.

Only release contents are hashed.  The OIC receipt, instance settings and
service-owned state stay outside the artifact and survive a service restart.
The executor supplies the resolved release and bindings, never a command.
"""
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile

from host.seed_process import Pool, wait_http
from providers import local_oic, official_apps, oic
from sdk.contract import Refusal, label, require
from sdk.manifest import inside, snapshot
from start import save


CHANNEL = "server"
MEMORY = "search_memory load_memory list_recent trace_memory record_experience submit_findings"
# Package code, granted consumer actions. Installation and servicing are local
# OIC operations, separate from permission to invoke the published actions.
PACKAGES = {
    "registry": ("registry", official_apps.READ),
    "chat": ("loom-chat", official_apps.CHAT),
    "memory": ("memory-use", MEMORY),
}
UNITS = {"registry": "index", "chat": "server", "memory": "memory", "scene": "server"}


def oi_profile(root, realm):
    """Reserve the consumer grants before OIS starts, with no eager install."""
    return dict(app_config={}, grants=[
        dict(app=code, actions=actions.split()) for code, actions in PACKAGES.values()
    ])


def _identity(code):
    ref = oic.instance_ref(CHANNEL, CHANNEL, code, code)
    return ref, f"consumer:{ref}:OI_ACCESS"


def _private(path):
    require(path.resolve() == path and path.is_file()
            and (os.name == "nt" or not path.stat().st_mode & 0o077), "invalid_data_path")
    return path.read_text("utf8").strip()


def _credential(path, *, existing):
    if not existing and not path.exists():
        save(path, secrets.token_hex(32))
    key = _private(path)
    require(len(key) >= 32, "credential_missing")
    return key


def _copy(source, dest, entries):
    """Only package the named runtime files, excluding source-control state."""
    dest.mkdir()
    for item in entries:
        path = inside(source, item)
        if path.is_dir():
            snapshot(path)  # rejects links and special files before copying
            shutil.copytree(path, dest / item, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            require(path.is_file(), "invalid_path")
            shutil.copyfile(path, dest / item)


def _package(app, source, dest):
    if app in official_apps.PACKAGES:
        official_apps._package(app, inside(source, "apps/registry") if app == "registry" else source, dest)
    elif app == "memory":
        _copy(source, dest, ("memorylib", "memory_use.py", "app.yaml"))
    elif app == "scene":
        inside(source, "server.py")
        _copy(source, dest, [p.name for p in sorted(source.glob("*.py"))] + ["oiapp", "web"])
        example = "docs/spec/reference/examples/music-room.json"
        if (source / example).is_file():
            (dest / example).parent.mkdir(parents=True)
            shutil.copyfile(inside(source, example), dest / example)
        return
    else:
        raise Refusal("unknown_recipe")
    if app != "registry":
        import yaml
        manifest = dest / "app.yaml"
        doc = yaml.safe_load(manifest.read_text("utf8"))
        require(doc["app"]["code"] == PACKAGES[app][0], "wrong_package")
        cmd = doc["runtime"]["command"]
        require(cmd[0] in ("python", "python3") and cmd[-1] in ("chat_runner.py", "memory_use.py"),
                "unexpected_runtime")
        cmd[0] = sys.executable
        save(manifest, doc)


def reconcile_oiapp(cfg, home, release, action, code, settings):
    # The OIC provider verifies operator ownership, installed revision,
    # package bytes, autostart, ready replicas and registration.
    conf = dict(provider="oic", package=code, instance=code,
                config=settings,
                local=dict(binary=cfg["oic_binary"], config=cfg["oic_config"],
                           host=CHANNEL, channel=CHANNEL, state_dir=str(home / "oic")),
                releases={p.name: str(p / "app.yaml") for p in home.iterdir()
                          if re.fullmatch(r"[a-f0-9]{64}", p.name) and p.is_dir()
                          and not p.is_symlink() and (p / "app.yaml").is_file()})
    if code == "registry" and "publishers" in settings and action in ("start", "apply"):
        from host.seed_registry import upgrade_reader
        upgrade_reader(conf, release.name)
    local_oic.reconcile(conf, action, code, release.name)


class Apps:
    """One executor-owned directory per app. No ambient deployment credentials
    are inherited by a native service or passed to the OIC management CLI.
    """

    def __init__(self, root, cfg, realm):
        self.root, self.cfg, self.realm = Path(root), cfg, label(realm)
        self.pool = Pool()

    def _home(self, app):
        require(app in UNITS, "unknown_recipe")
        home = self.root.parent / "services" / app
        require(home.resolve() == home, "invalid_path")
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        return home

    def build(self, app, source, unit):
        home = self._home(app)
        require(unit == UNITS[app], "unexpected_unit")
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            output = Path(tmp) / "release"
            _package(app, source, output)
            revision = snapshot(output)
            release = home / revision
            if release.exists():
                require(snapshot(inside(home, revision)) == revision, "artifact_changed")
            else:
                output.rename(release)
        return revision

    def _config(self, home, app, payload):
        code = PACKAGES[app][0]
        ref, access = _identity(code)
        if app == "registry":
            from host.seed_registry import registry_settings
            return registry_settings(home, self.realm)
        if app == "memory":
            return dict(db=str(home / "memory.sqlite"), grants=[
                dict(instance_ref=ref, access_identity=access, issuer=self.realm, subject="local",
                     audience="local", purpose="memory", actions=MEMORY.split())])
        chat = dict(port=self.cfg.get("chat_port", 7820), operator=access,
                    actor=dict(issuer=self.realm, subject="local"), deployment=app, view_id=code,
                    database_url_file=str(home / "postgres.url"), token_file=str(home / "chat.token"),
                    redis_url_file=str(home / "redis.url"), redis_stream=f"loom:{self.realm}:events")
        if payload["action"] not in ("stop", "undeploy"):
            allocation = payload.get("bindings", {}).get("journal", {}).get("allocation", "")
            path = Path(payload.get("binding_files", {}).get("storage", ""))
            require(re.fullmatch(r"alloc-[0-9a-f]{24}", allocation)
                    and path == self.root / "allocations" / (allocation + ".url"), "allocation_missing")
            database = _private(path)
            bus = os.environ.get("LOOM_REDIS_URL", "")
            require(database.startswith(("postgresql://", "postgres://"))
                    and bus.startswith(("redis://", "rediss://")), "invalid_dependency")
            initializing = payload["action"] == "apply"
            for name, value in (("postgres.url", database), ("redis.url", bus)):
                if initializing and not (home / name).exists():
                    save(home / name, value)
                require(_private(home / name) == value, "binding_changed")
            _credential(home / "chat.token", existing=not initializing or (home / "oic").exists())
        return chat

    def _oiapp(self, app, home, release, payload):
        code, _ = PACKAGES[app]
        settings = self._config(home, app, payload)
        reconcile_oiapp(self.cfg, home, release, payload["action"], code, settings)
        if payload["action"] not in ("stop", "undeploy") and app == "chat":
            wait_http(None, settings["port"], "/health")

    def close(self):
        # OIC owns its own processes and preserves their autostart setting.
        self.pool.close()

    def _service(self, app, home, release, payload):
        action = payload["action"]
        if action in ("stop", "undeploy"):
            self.pool.stop(app)
            return
        database = home / "scene.sqlite"
        port = self.cfg.get("scene_port", 7841)
        env = {}
        for key, name in (("SCENE_TOKEN", "scene.token"), ("SCENE_APP_TOKEN", "scene-app.token")):
            env[key] = _credential(home / name, existing=action != "apply" or database.exists())
        args = ["--bind", "127.0.0.1", "--port", str(port), "--db", str(database)]
        self.pool.reconcile(app, action, home, release / "server.py", args, env, port, "/health")

    def execute(self, app, source, payload):
        home = self._home(app)
        require(payload["action"] in ("apply", "start", "probe", "stop", "restart", "undeploy"),
                "unsupported_intent")
        require(payload["unit"] == UNITS[app] and payload.get("replicas", 1) == 1, "unexpected_unit")
        revision = payload["artifact"]
        require(re.fullmatch(r"[0-9a-f]{64}", revision), "unexpected_artifact")
        release = inside(home, revision)
        require(snapshot(release) == revision, "artifact_changed")
        if app in PACKAGES:
            self._oiapp(app, home, release, payload)
        else:
            self._service(app, home, release, payload)
