"""Disposable local native site for the full-family RA exercise.

See docs/ra-evaluation.md. Only use trusted, clean source trees and a new
private directory. The controller and the target have distinct databases,
grants, Redis processes and OIS identities. Only the separate RA controller
gets the paid model key. This harness is launch-only and never emulates a
missing image or worker. Shutting it down also stops all target processes.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from contextlib import ExitStack, closing
from pathlib import Path

HERE = Path(__file__).resolve()
DEV = HERE.parents[1]
SRC = Path(os.getenv("LOOM_FAMILY_SOURCE", DEV.parent)).resolve()
EXT = ".exe" if os.name == "nt" else ""


def supplied(name):
    return Path(os.environ[name]).resolve(strict=True)


sys.path[:0] = [str(DEV), str(DEV / "tests")]
import psycopg
import redis
import yaml
from manager.plan import deployment_ref
from providers.oic import instance_ref
from ra_local import request
from ra_site import get, kill, port, postgres, save, wait
from sdk.contract import ACTION_GROUP
from sdk.manifest import snapshot


def check(condition, reason="lab validation failed"):
    if not condition:
        raise RuntimeError(reason)


def unique():
    return secrets.token_hex(24)


def cleanenv(**kw):
    return {
        **{
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "WINDIR",
                "SYSTEMROOT",
                "PATH",
                "TMP",
                "TEMP",
                "USERPROFILE",
                "HOME",
                "LOCALAPPDATA",
                "APPDATA",
            }
        },
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        **kw,
    }


def write(path, value):
    path.write_text(value, encoding="utf8")


def h(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run_command(root, app):
    msg = json.load(sys.stdin)
    key = secrets.token_hex(14)
    save(root / (key + ".req"), dict(project=app, payload=msg))
    answer = root / (key + ".ack")
    wait(answer.exists, "timeout", 45)
    print(answer.read_text("utf8"))
    answer.unlink()


def project_info(project):
    if project in ("postgres", "redis", "ois", "oic", "ra"):
        repo = "loom-remote-agent"
    elif project == "registry":
        repo = "loom-oi"
    elif project == "devops":
        repo = DEV.name
    elif project == "magpie":
        repo = "loom-magpie-use"
    elif project == "diagram":
        repo = "loom-diagram-use"
    elif project == "scene":
        repo = "3d-scene-use"
    else:
        repo = "loom-" + project
    path = DEV if project == "devops" else SRC / repo
    manifest = "deploy/" + project + "/deployment.yaml"
    if not (path / manifest).exists():
        manifest = "deploy/deployment.yaml"
    return repo, path, manifest, yaml.safe_load((path / manifest).read_text("utf8"))


def poll(fn, what):
    def once():
        try:
            return fn()
        except (ValueError, OSError, urllib.error.URLError, redis.RedisError, psycopg.Error):
            return None

    return wait(once, what, 18)


def appid(name):
    return instance_ref("lab", "lab", name, "")


def op(name):
    return "consumer:" + appid(name) + ":DEV_READ"


# Only attest inputs this sandbox actually supplies. In particular, a newly
# declared input cannot become available just because its name is in the file.
# The RA container is replaced by a pinned native executable and its settings.
PROVIDED = {
    "postgres": [],
    "redis": [],
    "ois": ["init_state"],
    "oic": ["init_state"],
    "registry": ["registry_binary", "index_storage", "registry_access"],
    "ra": ["runtime_image", "init_state", "model_route"],
    "chat": ["chat_server_package", "issuer_binding"],
    "memory": ["memory_storage"],
    "scene": ["scene_data", "scene_access"],
    "devops": ["manager_state", "bootstrap_identity"],
}
CATALOG = yaml.safe_load((DEV / "catalog/loom.yaml").read_text("utf8"))
ALL = CATALOG["suites"]["loom"]["applications"]
ENABLED = [name for name in ALL if name in PROVIDED]
UNAVAILABLE = set(ALL) - set(ENABLED)


def materialize(source, dest):
    """Never copy .git, local credentials, build outputs or previous lab state."""
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=source).decode().split("\0")
    declared = [f.relative_to(source).as_posix() for f in (source / "deploy").rglob("deployment.yaml")]
    if source == DEV:
        declared += ["catalog/loom.yaml", "catalog/official.json", "providers/store_host.py",
                     "docs/spec/reference/app-center.md", "docs/spec/reference/store-nodes.md"]
        for folder in ("manager", "sdk", "web"):
            declared.extend(
                f.relative_to(source).as_posix()
                for f in (source / folder).rglob("*")
                if f.suffix in {".py", ".js", ".css", ".html"}
            )
    for name in sorted(set(tracked + declared) - {""}):
        path = source / name
        if not path.exists() and not path.is_symlink():
            continue
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError(f"unavailable source file {name}")
        if path.suffix in {".pyc", ".pdb"}:
            continue
        target = dest / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(path, target)


def setup(root, db, stack):
    site = Native(root, stack)
    by_repo = {}
    sources = {}
    slots = {}
    for app in ALL:
        repo, path, manifest, doc = project_info(app)
        if repo not in by_repo:
            out = root / "src" / repo
            materialize(path, out)
            by_repo[repo] = (out, snapshot(out))
        out, sha = by_repo[repo]
        rev = "r" + sha[:12]
        if app in UNAVAILABLE:
            # The approved source exists. Return real missing inputs in the
            # assembly preview. No builder or execution program is provided.
            sources["source-" + app] = dict(
                project=app,
                current=rev,
                manifest=manifest,
                official=app,
                revisions={rev: dict(path=str(out), digest=sha)},
            )
            slots[app] = dict(project=app, units={}, checks={})
            continue
        (u,) = doc["units"]
        argv = [sys.executable, "-B", str(HERE), "adapter", str(root), app]
        delivery = dict(
            artifacts={u: dict(kind="binary", source="project", build=".")},
            units={u: dict(provider="native", artifact=u)},
            inputs=PROVIDED[app],
        )
        sources["native-" + app] = dict(
            project=app,
            current=rev,
            manifest=manifest,
            official=app,
            builder=dict(argv=argv),
            revisions={rev: dict(path=str(out), digest=sha)},
            delivery=delivery,
        )
        slot = dict(project=app, units={u: dict(provider="native", argv=argv)}, wait=16, checks={})
        if app == "postgres":
            slot["provides"] = dict(
                database=dict(
                    driver="postgres",
                    capabilities=["postgres"],
                    admin_url_file=str(root / "business" / "admin"),
                    capacity=6,
                    outputs={"cluster_id": site.realm + "-pg"},
                )
            )
        else:
            slot["capabilities"] = [cap for r in doc.get("provides", {}).values() for cap in r["capabilities"]]
        slots[app] = slot
        site.spec[app] = doc
        site.source[app] = out
        site.sha[app] = sha
    env = dict(
        slots=slots,
        modes=["host", "external", "shared"],
        **CATALOG,
        resources={
            "bus": dict(
                mode="external",
                capabilities=["redis"],
                deployment=deployment_ref("lab", "redis"),
                outputs={
                    "service_id": site.realm + "-redis",
                    "logical_db": 0,
                    "notification_stream": site.stream,
                },
            )
        },
    )
    actions = [a for a, group in ACTION_GROUP.items() if group == "devops-observe"]
    # Let the lab agent verify the deployments it just installed. This grant
    # is scoped to the disposable environment and its listed deployments.
    actions.extend(["build", "publish", "deploy", "save_project", "healthcheck"])
    grant = dict(
        actions=actions,
        approvals=actions,
        token_env="RA_SITE_GRANT",
        projects=ALL,
        environments=["lab"],
        deployments=[deployment_ref("lab", a) for a in ALL],
        sources=list(sources),
        intents=[],
        modes=env["modes"],
        resources=["*"],
        allocations=["*"],
    )
    save(
        db.path / "site.json",
        dict(version=1, sources=sources, environments={"lab": env}, grants={"lab": grant}),
    )
    site.package()
    return site


class Native:
    def __init__(self, root, stack):
        self.root, self.stack = root, stack
        self.realm = "sandbox-" + secrets.token_hex(4)
        self.stream = "loom:" + self.realm + ":events"
        self.spec, self.source, self.sha = {}, {}, {}
        self.running, self.artifacts, self.bindings = {}, {}, {}
        self.dbnames = {}
        self.ports = {}
        for name in ["redis", "ois", "ra", "chat", "scene", "devops"]:
            p = port()
            while p in self.ports.values():
                p = port()
            self.ports[name] = p
        self.secrets = {
            k: unique()
            for k in (
                "DEV_LINK",
                "DEV_READ",
                "DEV_ADMIN",
                "DEV_CHANNEL",
                "CHAT_TOKEN",
                "RA_TOKEN",
                "SCENE_TOKEN",
                "SCENE_APP_TOKEN",
            )
        }
        self.redis_access = {k: unique() for k in ("chat", "ois", "ra", "verify")}
        self.redis_url = {
            k: f"redis://{k}:{password}@127.0.0.1:{self.ports['redis']}/0"
            for k, password in self.redis_access.items()
        }
        self.url = "http://127.0.0.1:" + str(self.ports["ois"])
        self.apps = {"chat": "loom-chat", "registry": "registry", "memory": "memory-use"}
        bindir = supplied("LOOM_OI_BIN")
        self.bins = {
            "ra": supplied("LOOM_TEST_BIN"),
            "ois": bindir / ("ois" + EXT),
            "oic": bindir / ("oic" + EXT),
            "postgres": supplied("LOOM_PG_BIN") / ("postgres" + EXT),
            "redis": supplied("LOOM_REDIS_SERVER"),
        }
        self.out = {}
        self.stack.callback(self.cleanup)

    def cleanup(self):
        for name in ("chat-token", "redis-url", "chat-db", "redis.conf", "business/admin"):
            (self.root / name).unlink(missing_ok=True)
        for path in (self.root / "manager" / "allocations").glob("*.url"):
            path.unlink()

    def package(self):
        from importlib.util import module_from_spec, spec_from_file_location

        spec = spec_from_file_location("chat_build", self.source["chat"] / "ci/build.py")
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        folder = self.root / "chat"
        folder.mkdir()
        contents = module.service_files(
            {Path(n).name: (self.source["chat"] / n).read_bytes() for n in module.INPUTS}
        )
        for k, v in contents.items():
            (folder / k).write_bytes(v)
        for app, src in [
            ("memory", self.source["memory"]),
            ("registry", supplied("LOOM_REGISTRY_APP").parent),
            ("code-mode", supplied("LOOM_CODE_MODE_APP").parent),
        ]:
            shutil.copytree(
                src, self.root / app, ignore=shutil.ignore_patterns(".git", "__pycache__", "target")
            )
        for a in ["memory", "chat"]:
            p = self.root / a / "app.yaml"
            doc = yaml.safe_load(p.read_text("utf8"))
            doc["runtime"]["command"][0] = sys.executable
            save(p, doc)

    def env(self, *keys, **kw):
        return cleanenv(**{k: self.secrets[k] for k in keys}, **kw)

    def start(self, name, cmd, env, cwd=None):
        log = self.stack.enter_context((self.root / (name + ".log")).open("ab"))
        proc = subprocess.Popen(
            cmd, cwd=cwd or self.root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log
        )
        self.stack.callback(kill, proc)
        self.running[name] = proc

    def exported(self):
        return request(self.url, "/api/v1/consumer/instances", self.secrets["DEV_READ"])["instances"]

    def appready(self, app):
        return next((r for r in self.exported() if r["app"] == app and r["ready"] and r["actions"]), None)

    def ctl(self, *args, check=True):
        cmd = [self.bins["oic"], "--config", self.root / "oic.yaml", *args]
        res = subprocess.run(
            cmd, cwd=self.root, env=self.env("DEV_CHANNEL"), capture_output=True, timeout=20, check=False
        )
        if res.returncode and check:
            (self.root / "oic-error.log").write_bytes(res.stderr)
            raise ValueError("OIC command failed " + str(args[0]))
        return res.returncode == 0

    def close_oic(self):
        if self.running["oic"].poll() is None:
            self.ctl("stop", check=False)
            try:
                self.running["oic"].wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def launch(self, a, dbpath=None):
        p = self.ports.get(a)
        if dbpath:
            url = Path(dbpath).read_text("utf8").strip()
            self.dbnames[a] = psycopg.conninfo.conninfo_to_dict(url)["dbname"]
        if a == "postgres":
            folder = self.root / "business"
            folder.mkdir()
            self.pg = postgres(folder, self.stack) + "?sslmode=disable"
            write(folder / "admin", self.pg)
        elif a == "redis":
            cfg = self.root / "redis.conf"
            links = f"~loom:{self.realm}:ra:ois:v1 ~loom:{self.realm}:ois:ra:v1"
            ops = "+ping +xadd +xreadgroup +xgroup|create +xack +xautoclaim"
            acl = ["bind 127.0.0.1", f"port {p}", 'save ""', "appendonly no", "user default off"]
            acl.append(f"user ra on >{self.redis_access['ra']} ~{self.stream} {links} {ops}")
            acl.append(f"user ois on >{self.redis_access['ois']} {links} {ops}")
            acl.append(
                f"user chat on >{self.redis_access['chat']} ~{self.stream} +ping +xread +xrevrange +xadd"
            )
            acl.append(f"user verify on >{self.redis_access['verify']} ~{self.stream} +ping +xlen")
            write(cfg, "\n".join(acl) + "\n")
            self.start(a, [self.bins[a], cfg.name], self.env())
            self.redis = redis.Redis.from_url(self.redis_url["verify"], socket_connect_timeout=0.5)
            poll(self.redis.ping, "redis start")
        elif a == "ois":
            apps = {
                "code-mode": ["execute"],
                "memory-use": ["search_memory"],
                "registry": ["search_packages"],
                "loom-chat": ["list_scopes", "open_dm", "send_message", "read_history"],
            }
            grants = [
                dict(channel="lab", app=code, actions=names, access=dict(credential_env="DEV_READ"))
                for code, names in apps.items()
            ]
            server = dict(
                version=1,
                state_dir="./ois",
                server=dict(listen=self.url[7:], public_url=self.url, data_file="./ois/state.json"),
                admin=dict(token_env="DEV_ADMIN"),
                channels=dict(
                    lab=dict(
                        expected_host_id="lab",
                        credential_env="DEV_CHANNEL",
                        delegate_actions=["code-mode.execute"],
                    )
                ),
                core=dict(
                    realm=self.realm,
                    endpoint="ois",
                    database_env="DEV_DB",
                    redis_url_env="DEV_BUS",
                    peers=dict(ra=dict(key_env="DEV_LINK", consumer_token_env="DEV_READ")),
                ),
                instance_grants=grants,
            )
            save(self.root / "ois.yaml", server)
            self.start(
                a,
                [self.bins["ois"], "--config", "ois.yaml", "start", "--foreground"],
                self.env(
                    "DEV_ADMIN",
                    "DEV_LINK",
                    "DEV_READ",
                    "DEV_CHANNEL",
                    DEV_BUS=self.redis_url["ois"],
                    DEV_DB=url,
                ),
            )
            self.ois_id = poll(lambda: request(self.url, "/.well-known/loom-oi"), "OIS startup")["instance_id"]
        elif a == "oic":
            write(self.root / "chat-token", self.secrets["CHAT_TOKEN"])
            write(self.root / "redis-url", self.redis_url["chat"])
            chat = dict(
                port=self.ports["chat"],
                operator=op("loom-chat"),
                actor=dict(issuer="lab", subject="test"),
                deployment="chat-test",
                view_id="a",
                database_url_file=str(self.root / "chat-db"),
                token_file=str(self.root / "chat-token"),
                redis_url_file=str(self.root / "redis-url"),
                redis_stream=self.stream,
            )
            memory = dict(
                db=str(self.root / "memory.db"),
                grants=[
                    dict(
                        instance_ref=appid("memory-use"),
                        access_identity=op("memory-use"),
                        issuer="lab",
                        subject="test",
                        audience="test",
                        purpose="test",
                        actions=["search_memory"],
                    )
                ],
            )
            registry = dict(source="local", state_dir=str(self.root / "index"))
            client = dict(
                version=1,
                state_dir="./oic",
                host=dict(id="lab", name="Lab"),
                channel=dict(id="lab"),
                ois=dict(url=self.url, instance_id=self.ois_id, credential_env="DEV_CHANNEL"),
                app_config={
                    "code-mode": dict(state_dir=str(self.root / "programs")),
                    "loom-chat": chat,
                    "memory-use": memory,
                    "registry": registry,
                },
            )
            save(self.root / "oic.yaml", client)
            self.start(
                a,
                [self.bins["oic"], "--config", "oic.yaml", "start", "--foreground"],
                self.env("DEV_CHANNEL"),
            )
            self.stack.callback(self.close_oic)
            poll(
                lambda: (self.root / "oic/control.json").exists() and self.ctl("status", check=False),
                "OIC startup",
            )
            self.ctl("load", self.root / "code-mode/app.yaml")
            self.executor = poll(lambda: self.appready("code-mode"), "code-mode")["id"]
        elif a == "ra":
            peer = dict(
                realm=self.realm,
                origin=self.url,
                endpoint="ois",
                peer="ra",
                key_env="DEV_LINK",
                redis_url_env="LOOM_REDIS_URL",
                consumer_token_env="DEV_READ",
                executor=dict(
                    instance_ref=self.executor,
                    action="execute",
                    expected_source=dict(channel="lab", app="code-mode", action="execute"),
                ),
            )
            env = self.env(
                "DEV_LINK",
                "DEV_READ",
                LOOM_BIND=f"127.0.0.1:{p}",
                LOOM_HOME=str(self.root / "ra"),
                LOOM_DATABASE_URL=url,
                LOOM_NAMESPACE=self.realm,
                LOOM_OI_LOCAL_URL=self.url,
                LOOM_OI_LOCAL_OWNER="test",
                LOOM_OI_LOCAL_INSTANCE_ID=self.ois_id,
                LOOM_OI_LOCAL_WORKSPACE_TOKEN=self.secrets["DEV_READ"],
                LOOM_OI_PEERS=json.dumps({self.ois_id: peer}),
                LOOM_AUTH_JSON=json.dumps({self.secrets["RA_TOKEN"]: dict(owner="test", admin=True)}),
                LOOM_REDIS_URL=self.redis_url["ra"],
                LOOM_EVENT_BUS="redis",
                LOOM_REDIS_STREAM=self.stream,
                LOOM_MODEL_ROUTES=json.dumps(
                    {
                        "deepseek-flash": dict(
                            base_url="https://api.deepseek.com",
                            model="deepseek-flash",
                            api_key_env="DEEPSEEK_API_KEY",
                            replay_reasoning=True,
                        )
                    }
                ),
            )
            self.start(a, [self.bins["ra"]], env)
        elif a in self.apps:
            if a == "chat":
                write(self.root / "chat-db", url)
            self.ctl("load", self.root / a / "app.yaml")
            poll(lambda: self.appready(self.apps[a]), a + " ready")
        elif a == "devops":
            from manager.state import Store

            folder = self.root / "inner"
            key = unique()
            with closing(Store(folder, _url=url)):
                save(
                    folder / "site.json",
                    dict(
                        version=1,
                        sources={},
                        environments={"local": {"slots": {}}},
                        grants={
                            "internal": dict(
                                actions=["status", "discover"],
                                token_env="LAB_SELF",
                                projects=["*"],
                                environments=["local"],
                            )
                        },
                    ),
                )
            self.start(
                a,
                [
                    sys.executable,
                    "-B",
                    self.source[a] / "devops.py",
                    "--state",
                    folder,
                    "serve",
                    "--port",
                    str(p),
                ],
                self.env(LOOM_DEVOPS_DATABASE_URL=url, LAB_SELF=key),
                self.source[a],
            )
        elif a == "scene":
            self.start(
                a,
                [
                    sys.executable,
                    "-B",
                    self.source[a] / "server.py",
                    "--port",
                    str(p),
                    "--db",
                    str(self.root / "scene.sqlite"),
                ],
                self.env("SCENE_TOKEN", "SCENE_APP_TOKEN"),
            )
        else:
            raise ValueError("not configured")
        self.verify(a)

    def verify(self, a):
        if a in self.running:
            check(self.running[a].poll() is None, a + " failed")
        if a in ("scene", "chat", "ra", "devops"):
            poll(lambda: get(self.ports[a]), a + " /health")
        if a == "postgres":
            with psycopg.connect(self.pg) as c:
                check(c.execute("select 1").fetchone()[0] == 1)
        if a == "redis":
            check(self.redis.ping())
        if a == "ois":
            check(request(self.url, "/.well-known/loom-oi")["instance_id"] == self.ois_id)
        if a == "oic":
            check(self.appready("code-mode"))
        if a in self.apps:
            check(self.appready(self.apps[a]))

    def check_chat(self):
        actor = (
            base64.urlsafe_b64encode(json.dumps(dict(issuer="lab", subject="test")).encode())
            .decode()
            .rstrip("=")
        )
        headers = {
            "Authorization": "Bearer " + self.secrets["CHAT_TOKEN"],
            "X-Loom-Actor": actor,
            "Content-Type": "application/json",
        }

        def chat(action, **data):
            req = urllib.request.Request(
                "http://127.0.0.1:" + str(self.ports["chat"]) + "/api/action/" + action,
                data=json.dumps(data).encode(),
                headers=headers,
            )
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=8) as r:
                return json.load(r)

        dm = chat("open_dm", peer=dict(issuer="lab", subject="check"))["scope_id"]
        marker = secrets.token_hex(6)
        before = self.redis.xlen(self.stream)
        chat("send_message", scope_id=dm, content=dict(text=marker), idempotency_key=marker)
        check(any(m["content"]["text"] == marker for m in chat("read_history", scope_id=dm)["messages"]))
        poll(lambda: self.redis.xlen(self.stream) > before, "redis notification")
        return True

    def output(self):
        current = dict(
            healthy=list(self.artifacts), databases=self.dbnames, ports=self.ports, bindings=self.bindings
        )
        if "chat" in self.artifacts:
            if not self.out.get("chat_readback"):
                self.out["chat_readback"] = self.check_chat()
            current.update(self.out)
            current["stream_length"] = self.redis.xlen(self.stream)
        if "oic" in self.artifacts:
            current["published"] = sorted(r["app"] for r in self.exported() if r["ready"])
        save(self.root / "receipts.json", current)

    def digest(self, a):
        obj = self.bins.get(a, self.root / a)
        return h(obj) if a in self.bins else snapshot(obj if a in self.apps else self.source[a])

    def action(self, a, p):
        action = p["action"]
        check(a in self.spec)
        if action == "build":
            check(self.sha[a] == p["source_digest"], "build source digest")
            return dict(ok=True, digest=self.digest(a))
        check(p["artifact"] == self.digest(a), "artifact mismatch")
        check(p["deployment"] == deployment_ref("lab", a), "wrong deployment")
        expected = {}
        for key, dep in self.spec[a].get("dependencies", {}).items():
            val = p["bindings"][key]
            if dep.get("allocate"):
                check(val["provider"] == deployment_ref("lab", "postgres") and "allocation" in val)
                expected[key] = "postgres"
            elif dep.get("share") == "loom.events/bus":
                check(val["ref"] == "bus")
                expected[key] = "redis"
            else:
                target = dep.get("project") or dep["capabilities"][0]
                check(val["ref"] == deployment_ref("lab", target))
                expected[key] = target
            check(expected[key] in self.artifacts)
        if action == "probe":
            self.verify(a)
        elif action in ("apply", "start") and a not in self.artifacts:
            self.launch(a, p.get("binding_files", {}).get("storage"))
            self.artifacts[a] = p["artifact"]
            self.bindings[a] = expected
            self.output()
        else:
            raise RuntimeError("launch-only sandbox")
        return {"ok": True}

    def step(self):
        for path in self.root.glob("*.req"):
            msg = json.loads(path.read_text("utf8"))
            path.unlink()
            a, p = msg["project"], msg["payload"]
            print(a, p["action"], flush=True)
            try:
                answer = self.action(a, p)
            except (
                ValueError,
                KeyError,
                TypeError,
                OSError,
                RuntimeError,
                psycopg.Error,
                redis.RedisError,
                subprocess.SubprocessError,
            ):
                print(a, "failed", traceback.extract_tb(sys.exc_info()[2])[-1].name, flush=True)
                answer = {"ok": False}
            save(path.with_suffix(".ack"), answer)


def check_result(root, result):
    check(set(result["healthy"]) == set(ENABLED), "incomplete deployment")
    check(result.get("chat_readback") and result.get("stream_length", 0) > 0, "Chat delivery failed")
    check({"code-mode", "loom-chat", "memory-use", "registry"} <= set(result["published"]), "OIS catalog")
    databases = result["databases"]
    check(set(databases) == {"ra", "chat", "ois", "devops"}, "missing database")
    check(len(set(databases.values())) == len(databases), "multiple consumers using one database")
    # Compare physical evidence with the control plane. A successful adapter
    # invocation alone is not evidence that the Release was recorded.
    port = json.loads((root / "site-access.json").read_text("utf8"))["port"]
    info = request(
        f"http://127.0.0.1:{port}",
        "/v1/call",
        (root / "grant").read_text("utf8").strip(),
        dict(
            action="interaction.inspect",
            input=dict(view="assembly", environment="lab", query="loom"),
            request_id="verify-" + unique(),
        ),
    )
    rows = info["suites"][0]["items"]
    check(
        {row["application"] for row in rows if row["state"] == "running"} == set(ENABLED),
        "unexpected set of running applications",
    )
    blocked = {row["application"] for row in rows if row["state"] == "blocked" and row.get("missing")}
    check(blocked == UNAVAILABLE, "missing inputs were not reported")


def main():
    if sys.argv[1:2] == ["adapter"]:
        run_command(Path(sys.argv[2]), sys.argv[3])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "stop", "verify"])
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--lifetime", type=int, default=3600)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action != "serve":
        check(
            (root / "site-access.json").is_file() and (root / "receipts.json").is_file(),
            "not a live family site",
        )
        if args.action == "stop":
            (root / "stop").touch()
            return
        verify = root / "verify"
        verify.touch()
        wait(lambda: not verify.exists(), "verification", 30)
        result = json.loads((root / "receipts.json").read_text("utf8"))
        print(json.dumps(result))
        check_result(root, result)
        return
    for path in (DEV, SRC):
        check(not root.is_relative_to(path), "use a new directory outside all repositories")
    root.mkdir(mode=0o700, parents=True)
    from manager.state import Store

    os.environ.pop("DEEPSEEK_API_KEY", None)
    with ExitStack() as stack:
        os.environ["LOOM_DEVOPS_DATABASE_URL"] = postgres(root, stack)
        grant = root / "grant"
        os.environ["RA_SITE_GRANT"] = unique()
        write(grant, os.environ["RA_SITE_GRANT"])
        stack.callback(grant.unlink, missing_ok=True)
        db = stack.enter_context(closing(Store(root / "manager")))
        site = setup(root, db, stack)
        site.output()
        number = port()
        log = stack.enter_context((root / "manager.log").open("ab"))
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-B",
                DEV / "devops.py",
                "--state",
                db.path,
                "serve",
                "--port",
                str(number),
            ],
            cwd=DEV,
            stdout=log,
            stderr=log,
        )
        stack.callback(kill, proc)
        poll(lambda: (get(number) or {}).get("status") == "ok", "manager startup")
        save(root / "site-access.json", dict(port=number, grant_file=str(grant)))
        stack.callback((root / "site-access.json").unlink, missing_ok=True)
        stack.callback(lambda: [p.unlink(missing_ok=True) for p in (db.path / "allocations").glob("*.url")])
        print("Ready", f"http://127.0.0.1:{number}/", flush=True)
        until = time.monotonic() + args.lifetime
        while not (root / "stop").exists() and time.monotonic() < until:
            if proc.poll() is not None:
                raise RuntimeError("manager exited")
            site.step()
            if (root / "verify").exists():
                for app in site.artifacts:
                    site.verify(app)
                if "chat" in site.artifacts:
                    site.check_chat()
                site.output()
                (root / "verify").unlink()
            time.sleep(0.09)


if __name__ == "__main__":
    main()
