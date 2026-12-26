"""Opt-in real local OIS/OIC + Redis + PostgreSQL test of the DevOps providers.

Run python -B tests/oic_rollout_e2e.py from this checkout, with the Chat
dependencies installed in the Python on PATH. Set LOOM_OI_BIN to a directory
containing the new ois, oic and extracted apps/registry/app.yaml and runtime/.
Set LOOM_CHAT_SRC to the Chat checkout (defaults to the adjacent loom-chat).
LOOM_TEST_DATABASE_URL must point to disposable PostgreSQL with permission to
create and drop test databases. LOOM_REDIS_URL must point to a test Redis.
The fixture allocates three random databases and a unique event stream, and
creates fresh OIS/OIC identities and grants. No existing device is enrolled.

Registry only receives a private absolute postgres_dsn_file alongside its
source. Never point a pool at releases.json. Back up, freeze old writes and
import the index with oiapp-registry migrate, then retain it separately.
Use the original config to stop and undeploy a file-backed instance before
changing its binding. Never delete or edit receipts to bypass ownership.
The local rollout receipt pins the host/channel, package, settings and
revision. A lost result is accepted only for the transition previewed by
OIC, with unchanged instance exports. Explicit stop is also required once
when transferring a legacy Chat listener. No stop is used for later updates.
Failure and replay checks run with python -B -m unittest tests.test_oic_rollout.
"""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from providers import oic, runtime
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests.chat_fixture import chat_services, temporary_database

ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def alternate(site, slot, kind, root):
    """Make a second reproducible test tree without changing the Action contract."""
    source = site["sources"][slot["source"]]
    folder = root / (kind + "-v2")
    shutil.copytree(source["revisions"]["v1"]["path"], folder)
    package = folder / "package"
    (package / "build.txt").write_text("second build\n", encoding="utf8")
    digest = snapshot(package)
    slot["units"][kind]["releases"][digest] = str(package / "app.yaml")
    manifest = folder / "deploy/deployment.yaml"
    doc = json.loads(manifest.read_bytes())
    doc["artifacts"][kind]["version"] = digest
    manifest.write_text(compact(doc), encoding="utf8")
    source["revisions"]["v2"] = dict(path=str(folder), digest=snapshot(folder))


def exercise(site, name, scope, readback):
    env = site["environments"]["lab"]
    slot = env["slots"][name]
    kind = slot["local_service"]
    conf = slot["units"][kind]
    project = dict(source=slot["source"], project=slot["project"], manifest="deploy/deployment.yaml")
    versions = {}
    for version in ("v1", "v2"):
        release = runtime.resolve(site, project, version)
        release["artifacts"] = runtime.build(site, release)
        runtime.config_for(env, name, release)
        versions[version] = release
    dep = dict(name=name, environment="lab", bindings={}, deployment="lab/" + name)

    def change(intent, version="v1", key=None):
        runtime.action(site, slot, dep, versions[version], kind, intent, key or secrets.token_hex(8))
        if intent in ("stop", "undeploy"):
            return
        output = subprocess.check_output([conf["local"]["binary"], "--config", conf["local"]["config"],
                                          "app", "inspect", conf["instance"]])
        row = json.loads(output)
        assert row["registered"] and row["ready"]
        assert row["replicas"] == row["ready_replicas"] == dep.get("replicas", 1)
        return row

    first = change("apply")
    if kind == "chat":
        assert first["rollout"]["http_port"] == conf["config"]["port"]
    scope()
    alive = threading.Event()
    alive.set()
    calls, errors = [], []

    def traffic():
        while alive.is_set():
            try:
                readback()
                calls.append(time.monotonic())
            except Exception as exc:
                errors.append(str(exc))
            time.sleep(0.035)

    thread = threading.Thread(target=traffic, daemon=True)
    thread.start()
    try:
        dep.update(replicas=3, rolling=dict(max_unavailable=0, max_surge=1,
                                          min_ready_seconds=1, drain_timeout=30))
        for intent, version in (("scale", "v1"), ("apply", "v2"), ("apply", "v1")):
            count = len(calls)
            row = change(intent, version)
            assert first["exports"] == row["exports"] and len(calls) > count, errors[:1]
        restarted = change("restart", key="same-operation")
        assert restarted["revision"] != row["revision"]
        assert change("restart", key="same-operation")["revision"] == restarted["revision"]
        dep["replicas"] = 2
        change("scale")
    finally:
        alive.clear()
        thread.join()
        gap = max((b-a for a, b in zip(calls, calls[1:])), default=0)
        print(kind, "reads", len(calls), "errors", len(errors), "max gap ms", round(gap*1000), flush=True)
    assert not errors, errors[:2]
    change("stop")
    change("start")
    readback()
    change("undeploy")
    print(kind, "PASS 1 -> 3, update, rollback, restart + replay, 2, stop/start, remove", flush=True)
    if kind == "chat":
        capacity = slot.pop("max_replicas")
        dep.pop("replicas")
        dep.pop("rolling")
        runtime.action(site, slot, dep, versions["v1"], kind, "apply", "legacy")
        slot["max_replicas"] = capacity
        dep["replicas"] = 2
        try:
            change("scale")
        except Refusal as exc:
            assert exc.code == "chat_listener_migration_required"
        else:
            raise AssertionError("legacy listener was silently stopped")
        readback()
        change("stop")
        assert change("start")["rollout"]["http_port"] == conf["config"]["port"]
        readback()
        change("undeploy")
        print("chat PASS legacy listener stays up until explicit stop + transfer", flush=True)


def main():
    bins = Path(os.environ["LOOM_OI_BIN"]).resolve()
    chat = Path(os.environ.get("LOOM_CHAT_SRC", ROOT.parent / "loom-chat")).resolve()
    suffix = ".exe" if os.name == "nt" else ""
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        binding, _, _ = stack.enter_context(chat_services(root))
        registry = stack.enter_context(temporary_database())
        ois = stack.enter_context(temporary_database())
        dsn = root / "registry.dsn"
        dsn.touch(mode=0o600)
        dsn.write_text(registry, encoding="utf8")
        payload = b"registry integration test"

        class Artifact(BaseHTTPRequestHandler):
            def do_GET(self):
                assert self.path == "/sample.zip"
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        store = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Artifact))
        threading.Thread(target=store.serve_forever, daemon=True).start()
        stack.callback(store.shutdown)
        base = "http://127.0.0.1:" + str(store.server_port)
        addr = "127.0.0.1:" + str(port())
        origin = "http://" + addr
        client = root / "oic.yaml"
        client.write_text(compact(dict(
            version=1, state_dir=".oic", host=dict(id="lab", name="lab"),
            channel=dict(id="lab"), ois=dict(url=origin, credential_file="key"))))
        site = dict(sources={}, environments={"lab": dict(slots={})})
        slots = site["environments"]["lab"]["slots"]
        grants = []
        for kind in ("registry", "chat"):
            args = [sys.executable, "-B", "-m", "providers.official_apps", kind,
                    "--environment", "lab", "--revision", "v1", "--oic", str(bins / ("oic" + suffix)),
                    "--config", str(client), "--host", "lab", "--channel", "lab", "--ois", origin,
                    "--out", str(root / kind), "--receipt-dir", str(root / "receipts"),
                    "--data-dir", str(root / (kind + "-state")), "--payload"]
            if kind == "registry":
                args.extend([str(bins / "apps/registry"), "--postgres-dsn-file", str(dsn),
                             "--publisher", "official", "--artifact-origin", base])
            else:
                args.extend([str(chat), "--chat-token-file", str(root / "chat.key"), "--port", str(port())])
                for key, value in binding.items():
                    args.extend(["--" + key.replace("_", "-"), value])
            subprocess.run(args, cwd=ROOT, check=True)
            doc = json.loads((root / kind / "site.patch.json").read_bytes())
            assert registry not in compact(doc)
            site["sources"].update(doc["sources"])
            slots.update(doc["environments"]["lab"]["slots"])
            grants.extend(json.loads((root / kind / "ois.patch.json").read_bytes())["instance_grants"])
            alternate(site, next(s for s in slots.values() if s["local_service"] == kind), kind, root)
        keys = {item["access"]["credential_env"]: secrets.token_hex(24) for item in grants}
        keys.update(ADMIN=secrets.token_hex(24), CHANNEL=secrets.token_hex(24))
        server = root / "ois.yaml"
        server.write_text(compact(dict(version=1, state_dir=".ois", server=dict(
            listen=addr, public_url=origin, data_file="state.json"), admin=dict(token_env="ADMIN"),
            core=dict(realm=binding["redis_stream"].split(":")[1], endpoint="ois",
                      database_env="OIS_DB", redis_url_env="OIS_REDIS"),
            channels=dict(lab=dict(expected_host_id="lab", credential_env="CHANNEL")), instance_grants=grants)))
        (root / "key").write_text(keys["CHANNEL"])
        stack.enter_context(patch.dict(os.environ, keys))
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "HOME", "TEMP", "TMP", "APPDATA", "USERPROFILE", "TMPDIR"}}
        ois_env = dict(env, **keys, OIS_DB=ois, OIS_REDIS=os.environ["LOOM_REDIS_URL"])
        for role, config in (("ois", server), ("oic", client)):
            argv = [str(bins / (role + suffix)), "--config", str(config)]
            options = dict(cwd=root, env=ois_env if role == "ois" else env,
                           stdout=subprocess.DEVNULL, timeout=30, check=True)
            subprocess.run(argv + ["start"], **options)
            stack.callback(subprocess.run, argv + ["stop"], **options)

        def call(name, action, **args):
            probe = slots[name]["consumer"]
            return oic.instance_call(probe, probe["instance_ref"], name, action, args)

        sha = hashlib.sha256(payload).hexdigest()

        def publish():
            probe = dict(slots["registry"]["consumer"], token_env="LOOM_REGISTRY_PUBLISH")
            oic.instance_call(probe, probe["instance_ref"], "registry", "publish_package", dict(
                manifest=dict(name="demo", version="1.2", platform="linux", arch="amd64"),
                artifact_ref=dict(url=base + "/sample.zip",
                                  file_ref=dict(store="test", file_id="sample",
                                                size_bytes=len(payload), sha256=sha))))

        def read_registry():
            result = call("registry", "search_packages", keyword="demo")
            assert result["source"] == "lab" and result["items"][0]["sha256"] == sha

        group = {}

        def prepare_chat():
            group["scope_id"] = call("loom-chat", "create_group", title="Test", members=[])["scope_id"]
            call("loom-chat", "send_message", **group, content={"text": "hello"}, idempotency_key="hello")

        opener = build_opener(ProxyHandler({}))
        chat_port = slots["loom-chat"]["units"]["chat"]["config"]["port"]

        def read_chat():
            with opener.open(f"http://127.0.0.1:{chat_port}/health", timeout=3) as response:
                assert response.status == 200
            msg, = call("loom-chat", "read_history", **group)["messages"]
            assert msg["content"] == {"text": "hello"}

        exercise(site, "registry", publish, read_registry)
        exercise(site, "loom-chat", prepare_chat, read_chat)


if __name__ == "__main__":
    main()
