"""Standard OI composition. Adopt the live seed via the normal store workflow.

Only the local operator supplies the private directory and delivery adapters.
The HTTP manager never accepts program paths from an installation request.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from contextlib import closing, ExitStack
from http.client import HTTPConnection
from pathlib import Path

HERE = Path(__file__).resolve()
DEV = HERE.parents[1]
sys.path.insert(0, str(DEV))

from start import lock, save
from sdk.contract import ACTION_GROUP, Refusal, digest, label, require
from sdk.manifest import snapshot
from manager.plan import deployment_ref

ENV = "local"
BASE = ("postgres", "redis", "ois", "oic", "devops")
UNITS = dict(postgres="database", redis="cache", ois="server", oic="host", devops="manager", ra="web")


def read(p):
    return p.read_text(encoding="utf8").strip()


def pin(path, value):
    if not path.exists():
        save(path, value)
    require(read(path) == value, "standard_oi_binding_changed")


def credential(path, required=False):
    if not required and not path.exists():
        save(path, secrets.token_hex(32))
    require(path.is_file() and not path.is_symlink() and len(read(path)) >= 24, "credential_missing")
    return read(path)


def declaration(app):
    unit = UNITS[app]
    spec = dict(native=dict(file="artifact.json"))
    doc = dict(version=2, project=app, units={unit: spec}, maintenance=dict(on_failure="rollback"))
    if app in BASE:
        doc["provides"] = {unit: dict(unit=unit, capabilities=[app])}
    if app in ("oic", "ra"):
        spec["bindings"] = {"server": "oi"}
        doc["dependencies"] = {"oi": dict(kind="deployment", capabilities=["ois"], share="loom.oi/server")}
    if app == "ra":
        spec["bindings"] = dict(storage="db", events="bus", tools="oi", host="client")
        doc["dependencies"].update(
            db=dict(kind="resource", capabilities=["postgres"], share="loom.events/store", allocate=True),
            bus=dict(kind="resource", capabilities=["redis"], share="loom.events/bus"),
            client=dict(kind="deployment", project="oic", capabilities=["oic"]))
    return doc


def package(root, app, identity):
    folder = root / "packages" / app / digest(identity)
    folder.mkdir(parents=True, exist_ok=True)
    pin(folder / "artifact.json", json.dumps(identity, sort_keys=True))
    pin(folder / "deployment.yaml", json.dumps(declaration(app), sort_keys=True))
    return dict(path=str(folder), manifest="deployment.yaml",
                argv=[sys.executable, "-I", "-B", str(HERE), "adapter", str(root), app])


def configure(root, cfg, realm, identities, recipes=None):
    import yaml
    from manager.catalog import SERVICES
    sources, slots, bindings = {}, {}, {}
    local = []
    packages = {a: package(root, a, identity) for a, identity in identities.items()}
    for name, extra in cfg.get("packages", {}).items():
        require(label(name) not in UNITS, "reserved_package")
        packages[name] = extra
    if recipes:
        packages.update(recipes.packages)
    for app, item in packages.items():
        folder = Path(item["path"]).resolve(strict=True)
        manifest = item["manifest"]
        file = (folder / manifest).resolve(strict=True)
        require(file.is_relative_to(folder), "bad_manifest")
        doc = yaml.safe_load(read(file))
        require(doc["project"] == app and doc["units"], "wrong_manifest")
        units = list(doc["units"])
        argv = item["argv"]
        sha = snapshot(folder)
        rev = "r" + sha[:16]
        key = "standard-" + app
        if app in SERVICES:
            bindings["loom/" + app] = key
            identity = dict(official=app)
        else:
            # An operator-supplied package need not belong to the public catalog.
            bindings["delivery/" + app] = key
            identity = dict(store_key="delivery/" + app)
            local.append(dict(id=app, name=app, kind="app", version=rev, category="本机交付",
                              description="使用本机已核验的交付包和部署清单。", platforms=[sys.platform],
                              source=dict(manifest=manifest)))
        version = dict(path=str(folder), digest=sha)
        builder = dict(argv=argv)
        if item.get("recipe"):
            version["origin"] = dict(item["origin"], kind="github", label=item["origin"]["repository"])
            builder.update(timeout=720)
        sources[key] = dict(
            project=app, current=rev, manifest=manifest, **identity, builder=builder,
            revisions={rev: version},
            delivery=dict(artifacts={u: dict(kind="binary", source="project", build=".") for u in units},
                          units={u: dict(provider="native", artifact=u) for u in units}, inputs=item.get("inputs", [])))
        slot = dict(project=app, units={u: dict(provider="native", argv=argv) for u in units}, checks={}, wait=25)
        if app == "postgres":
            slot["provides"] = dict(database=dict(
                driver="postgres", capabilities=["postgres"], admin_url_file=str(root / "pg.url"),
                capacity=32, outputs=dict(cluster_id=realm + "-pg")))
        else:
            slot["capabilities"] = [c for v in doc.get("provides", {}).values() for c in v["capabilities"]]
        slots[app] = slot
    env = dict(
        slots=slots, store_bindings=bindings, modes=["host", "external", "shared"],
        **yaml.safe_load(read(DEV / "catalog/loom.yaml")),
        resources=dict(bus=dict(
            mode="external", capabilities=["redis"], deployment=deployment_ref(ENV, "redis"),
            outputs=dict(service_id=realm + "-redis", logical_db=0, notification_stream=stream(realm)))))
    actions = [a for a, group in ACTION_GROUP.items() if group == "devops-observe"]
    actions.extend(["build", "publish", "deploy", "save_project", "healthcheck"])
    grant = dict(actions=actions, approvals=actions, projects=list(slots), environments=[ENV],
                 deployments=[deployment_ref(ENV, a) for a in slots], sources=list(sources),
                 intents=[], audit=["logs"], modes=env["modes"], resources=["*"], allocations=["*"])
    seed = dict(version=1, environment=ENV)
    if recipes and recipes.missing:
        seed["unavailable"] = recipes.missing
    if local:
        seed["delivery"] = sorted(local, key=lambda entry: entry["id"])
        grant["store_sources"] = ["delivery"]
    operator = dict(grant, token_env="LOOM_DEVOPS_LOCAL_CONSOLE",
                    actions=actions + ["manage_hosts", "manage_store"],
                    approvals=actions + ["manage_hosts", "manage_store"])
    # Catalog visibility follows the operator's subscriptions. This doesn't
    # grant source management, repository access or additional deployment slots.
    agent = dict(grant, token_env="LOOM_DEVOPS_LOCAL_AGENT", store_sources=["*"])
    return dict(version=1, standard_oi=seed, sources=sources, environments={ENV: env},
                grants=dict(console=operator, agent=agent))


def stream(realm):
    return "loom:" + realm + ":events"


def call(port, action=None, **args):
    with closing(HTTPConnection("127.0.0.1", port, timeout=30)) as conn:
        if action:
            body = dict(action="interaction." + action, input=args, request_id=secrets.token_hex(16))
            conn.request("POST", "/v1/call", json.dumps(body).encode(), {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + os.environ["LOOM_DEVOPS_LOCAL_CONSOLE"]})
        else:
            conn.request("GET", "/health")
        response = conn.getresponse()
        raw = response.read()
        if not action:
            return response.status == 200
        result = json.loads(raw)
        require(response.status == 200, result.get("error", "manager_unavailable"))
        return result


def catalog_item(target):
    source, slash, item = target.partition("/")
    return label(source) + "/" + label(item) if slash else "loom/" + label(source)


def install(port, app):
    options = call(port, "options", intent="install", item=catalog_item(app), environment=ENV)
    require(len(options["items"]) == 1, "ambiguous_install")
    preview = call(port, "preview", ref=options["items"][0]["ref"], changes={})
    if preview["state"] == "no_change":
        return "reused"
    require(preview["state"] == "ready" and preview.get("approval") == "approved",
            next((s["code"] for s in preview.get("steps", []) if s.get("code")), "installation_blocked"))
    receipt = call(port, "apply", plan_ref=preview["plan_ref"], confirm=True)
    deadline = time.monotonic() + 180
    while receipt["status"] in ("queued", "running"):
        require(time.monotonic() < deadline, "installation_pending")
        time.sleep(.25)
        receipt = call(port, "get_operation", operation_id=receipt["operation_id"])
    require(receipt["status"] == "succeeded", receipt.get("code") or "installation_failed")
    return "installed"


def adapter(root, app):
    key = secrets.token_hex(16)
    path = root / "queue" / key
    payload = json.load(sys.stdin)
    save(path.with_suffix(".req"), dict(app=app, payload=payload))
    reply = path.with_suffix(".ack")
    deadline = time.monotonic() + (710 if payload["action"] == "build" else 48)
    while not reply.exists():
        require(time.monotonic() < deadline, "provider_timeout")
        time.sleep(.05)
    print(read(reply))
    reply.unlink()

def file_sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Runtime:
    def __init__(self, root, cfg):
        self.root, self.cfg = root, cfg
        self.ra = None
        self.bind = cfg.get("bind", "127.0.0.1")
        require(self.bind in ("127.0.0.1", "0.0.0.0"), "invalid_bind")
        module = importlib.util.spec_from_file_location("standard_oi", cfg["ra_script"])
        self.oi = importlib.util.module_from_spec(module)
        module.loader.exec_module(self.oi)
        self.connection = Path(cfg["oi_connection"])
        self.realm = self.oi.from_file(self.connection)["LOOM_NAMESPACE"]
        self.ids = {app: dict(app=app, realm=self.realm) for app in UNITS}
        for app in ("ois", "oic", "ra"):
            self.ids[app]["sha256"] = file_sha(cfg[app + "_binary"])
        self.ids["ra"]["binding"] = file_sha(cfg["ra_script"])
        self.ids["devops"]["sha256"] = digest([
            (str(p.relative_to(DEV)), file_sha(p)) for folder in ("host", "web", "manager", "sdk", "providers")
            for p in sorted((DEV / folder).rglob("*.py"))])
        for app in ("postgres", "redis"):
            # DB service identity belongs to the paired volume, not a
            # particular patch release of the upstream container image.
            self.ids[app]["major"] = self.probe(app).split(".")[0]
        self.sources = {}
        self.reused = set()
        self.issues = {}
        from host.seed_sources import Recipes
        self.recipes = Recipes(root, cfg, self.realm)

    def probe(self, app):
        cfg = self.cfg
        if app == "postgres":
            import psycopg
            with psycopg.connect(read(self.root / "pg.url"), connect_timeout=5) as con:
                return con.execute("show server_version").fetchone()[0]
        if app == "redis":
            import redis
            with redis.Redis.from_url(os.environ["LOOM_REDIS_URL"], socket_timeout=5) as client:
                return client.info("server")["redis_version"]
        if app == "ois":
            require(self.oi.from_file(self.connection)["LOOM_NAMESPACE"] == self.realm, "oi_identity_changed")
        elif app == "oic":
            out = subprocess.run([cfg["oic_binary"], "--config", cfg["oic_config"], "--json", "status"],
                                 capture_output=True, timeout=8, check=True)
            row = json.loads(out.stdout)
            require(row["running"] and row["status"]["connected"], "oic_disconnected")
        elif app == "devops":
            require(call(cfg["port"]), "manager_unavailable")
        elif app == "ra":
            require(self.ra and self.ra.poll() is None and call(cfg["ra_port"]), "ra_unavailable")
        else:
            raise Refusal("unknown_app")
        return True

    def start_ra(self, file):
        require(file and Path(file).resolve().is_relative_to((self.root / "allocations").resolve()),
                "allocation_required")
        require(Path(file).is_file(), "allocation_missing")
        if self.ra and self.ra.poll() is None:
            require(self.storage == file, "allocation_changed")
            return
        token = credential(self.root / "ra.token", (self.root / "ra").exists())
        env = {k: v for k, v in os.environ.items() if v and k.upper() in {
            "WINDIR", "SYSTEMROOT", "PATH", "TMP", "TEMP", "USERPROFILE", "HOME",
            "LOCALAPPDATA", "APPDATA", "DEEPSEEK_API_KEY", "SSL_CERT_FILE"}}
        env.update(self.oi.from_file(self.connection))
        env.update(LOOM_BIND=self.bind + ":" + str(self.cfg["ra_port"]), LOOM_HOME=str(self.root / "ra"),
                   LOOM_DATABASE_URL=read(Path(file)), LOOM_EVENT_BUS="redis",
                   LOOM_REDIS_URL=os.environ["LOOM_REDIS_URL"], LOOM_REDIS_STREAM=stream(self.realm),
                   LOOM_AUTH_JSON=json.dumps({token:dict(owner="local", admin=True, approve=True)}))
        with (self.root / "ra.log").open("ab") as log:
            self.storage = file
            self.ra = subprocess.Popen([self.cfg["ra_binary"]], cwd=self.root, env=env,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        deadline = time.monotonic() + 28
        while self.ra.poll() is None and time.monotonic() < deadline:
            try:
                if call(self.cfg["ra_port"]) and self.ra.poll() is None:
                    return
            except OSError:
                pass
            time.sleep(.15)
        self.stop_ra()
        raise Refusal("ra_start_failed")

    def stop_ra(self):
        if self.ra and self.ra.poll() is None:
            self.ra.terminate()
            try:
                self.ra.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.ra.kill()
                self.ra.wait()
        self.ra = None

    def execute(self, app, payload):
        action = payload["action"]
        if app not in UNITS and app not in self.recipes.packages:
            from manager import store_native
            # The HTTP server closes its startup connection. Read newly accepted
            # profiles through an independent, short-lived site connection.
            with closing(self.reopen()) as db:
                store_native.attach(self, app, db.get(store_native.KIND, app))
        if app in self.recipes.packages:
            return self.recipes.execute(app, payload, self.sources[app])
        package_id = digest(self.ids[app])
        if action == "build":
            require(self.sources[app] == payload["source_digest"], "changed_source")
            if app != "ra":
                self.probe(app)
            return dict(ok=True, digest=package_id)
        require(payload["artifact"] == package_id and payload["deployment"] == deployment_ref(ENV, app),
                "unexpected_artifact")
        if action in ("stop", "undeploy") and app == "ra":
            self.stop_ra()
            return dict(ok=True)
        require(action in ("apply", "start", "probe"), "protected_seed")
        if app == "ra" and action != "probe":
            self.start_ra(payload.get("binding_files", {}).get("storage"))
        self.probe(app)
        return dict(ok=True)

    def process(self, path):
        try:
            req = json.loads(read(path))
            result = self.execute(req["app"], req["payload"])
        except Exception as e:
            print("Local provider:", getattr(e, "code", type(e).__name__), flush=True)
            result = dict(ok=False, code=e.code) if isinstance(e, Refusal) else dict(ok=False)
        save(path.with_suffix(".ack"), result)
        path.unlink()

    def resume(self, db):
        # Reuse is independent of whether an operator has since disabled
        # the catalog. Only a matching deployment and release qualify.
        for app in UNITS:
            dep = db.get("deployment", deployment_ref(ENV, app), must=False)
            if not dep:
                continue
            try:
                require(dep["project"] == app and dep["state"] == "running", "deployment_not_running")
                release = db.get("release", dep["release_id"])
                require(release["source"] == "standard-" + app
                        and release["digest"] == self.sources[app]
                        and release["artifacts"][UNITS[app]] == digest(self.ids[app]), "release_changed")
                if app == "ra":
                    allocation = label(dep["bindings"]["db"]["allocation"])
                    self.start_ra(str(self.root / "allocations" / (allocation + ".url")))
                if app != "devops":
                    self.probe(app)
                    self.confirm_seed(db, dep)
                self.reused.add(app)
            except (Refusal, OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
                self.issues[app] = getattr(e, "code", "resume_failed")

    def confirm_seed(self, db, dep):
        if dep and dep.get("health") == "unknown" and (self.root / "before-registry.json").exists():
            with db.atomic():
                require(db.get("deployment", dep["deployment"]) == dep, "deployment_changed")
                db.put("deployment", dep["deployment"], dict(dep, health="healthy", observed_at=int(time.time()*1000)))

    def report(self, results):
        status = dict(state="ready", components=results)
        if self.issues:
            status.update(state="needs_attention", issues=self.issues, code=next(iter(self.issues.values())))
            print("Check App Center in DevOps:", self.issues, flush=True)
        save(self.root / "status.json", status)

    def bootstrap(self, target):
        results = {a:"reused" for a in self.reused}
        port = self.cfg["port"]
        for app in BASE:
            if app in self.issues:
                continue
            try:
                self.probe(app)
                if app == "devops" and app in results and (self.root / "before-registry.json").exists():
                    with closing(self.reopen()) as db:
                        self.confirm_seed(db, db.get("deployment", deployment_ref(ENV, app)))
                if app not in results:
                    results[app] = install(port, app)
                    self.probe(app)
            except (Refusal, OSError, subprocess.SubprocessError) as e:
                self.issues[app] = getattr(e, "code", "bootstrap_failed")
        if getattr(self, "registry", None) and not self.issues and "registry" not in results:
            try:
                results["registry"] = install(port, "registry")
            except (Refusal, OSError, subprocess.SubprocessError) as e:
                self.issues["registry"] = getattr(e, "code", "registry_bootstrap_failed")
        if target and not self.issues:
            # Leave the console available for fixing a missing or ambiguous
            # delivery. Never submit a partial or substitute plan.
            try:
                key = catalog_item(target)
                name = key[5:] if key.startswith("loom/") else key
                if name not in results:
                    results[name] = install(port, key)
                if key == "loom/ra":
                    self.probe("ra")
                    print("RA ready. Credentials in", self.root / "ra.token", flush=True)
            except (Refusal, OSError, subprocess.SubprocessError) as e:
                self.issues["install"] = getattr(e, "code", "installation_failed")
        self.report(results)
        print("DevOps ready. Credentials in", self.root / "console.token", flush=True)


def serve(root, cfg, stopping):
    from manager.state import Store
    from web import server
    require(cfg["version"] == 1 and not root.is_symlink(), "bad_config")
    root.mkdir(mode=0o700, exist_ok=True, parents=True)
    with lock(root / ".standard.lock"):
        fresh = not (root / "standard.json").exists()
        if fresh:
            require(not any(p.name not in {".standard.lock", "oi.token"} for p in root.iterdir()),
                    "reserved_for_existing_site")
        os.environ["LOOM_DEVOPS_LOCAL_AGENT"] = credential(root / "oi.token", True)
        registered = root / "registered.json"
        if registered.exists():
            require(all((root / f).is_file() for f in ("site.json", "site.id", "pg.url", "console.token")),
                    "site_incomplete")
        pin(root / "standard.json", json.dumps(dict(version=1, oi=digest(read(Path(cfg["oi_connection"]))),
            grant=digest(os.environ["LOOM_DEVOPS_LOCAL_AGENT"]), db=digest(os.environ["LOOM_DEVOPS_DATABASE_URL"]),
            redis=digest(os.environ["LOOM_REDIS_URL"])), sort_keys=True))
        os.environ["LOOM_DEVOPS_LOCAL_CONSOLE"] = credential(root / "console.token", (root / "site.json").exists())
        pin(root / "pg.url", os.environ["LOOM_SEED_PG_ADMIN_URL"])
        queue = root / "queue"
        queue.mkdir(mode=0o700, exist_ok=True)
        for old in queue.iterdir():
            if old.suffix in (".ack", ".req"):
                old.unlink()
        save(root / "status.json", dict(state="starting"))
        runtime = Runtime(root, cfg)
        errors = []
        with closing(Store(root)) as db, ExitStack() as services:
            from host import seed_registry
            runtime.recipes.configure(db, HERE, UNITS)
            site = configure(root, cfg, runtime.realm, runtime.ids, runtime.recipes)
            runtime.registry = seed_registry.lane_for(root.parent, runtime.realm)
            if runtime.registry:
                from host import registry_service
                require("registry" in runtime.recipes.packages, "registry_recipe_missing")
                registry_service.configure(site, runtime.registry)
            runtime.sources = {s["project"]:s["revisions"][s["current"]]["digest"] for s in site["sources"].values()}
            path = root / "site.json"
            if not path.exists():
                save(path, site)
            saved = json.loads(read(path))
            def registration(profile):
                return dict(site_id=str(db.site_id), site=digest(profile),
                            console=digest(os.environ["LOOM_DEVOPS_LOCAL_CONSOLE"]))
            if runtime.registry and ((root / "registry-upgrade.json").exists()
                                     or saved.get("distributions") != site["distributions"]):
                try:
                    seed_registry.migrate_site(db, runtime, site, saved, configure, registration)
                except Refusal as exc:
                    # A customized Registry remains operator-owned. Preserve the
                    # existing site and report drift without replacing its grants.
                    if (exc.code != "standard_site_changed" or "distributions" not in saved
                            or (root / "registry-upgrade.json").exists()):
                        raise
                else:
                    saved = site
            if not registered.exists():
                save(registered, registration(saved))
            require(json.loads(read(registered)) == registration(saved), "binding_changed")
            if saved != site and runtime.recipes.packages:
                # Materializing another pinned source after authorization may
                # only extend the original profile. Compare a full projection of
                # the old site before admitting even one additional slot.
                from types import SimpleNamespace
                pending = saved.get("standard_oi", {}).get("unavailable", {})
                prior = {k:v for k,v in runtime.recipes.packages.items() if k not in pending}
                if pending and not runtime.recipes.missing.keys() - pending.keys():
                    previous = configure(root, cfg, runtime.realm, runtime.ids,
                                         SimpleNamespace(packages=prior, missing=pending))
                    if runtime.registry:
                        registry_service.configure(previous, runtime.registry)
                    if previous == saved:
                        save(path, site)
                        save(registered, dict(site_id=str(db.site_id), site=digest(site),
                                              console=digest(os.environ["LOOM_DEVOPS_LOCAL_CONSOLE"])))
                        saved = site
            if saved != site:
                # Never replace the active grant, pin a new release or silently
                # reassign a running deployment during Compose startup.
                runtime.issues["delivery"] = "standard_site_changed"
            if runtime.registry and not runtime.issues:
                services.callback(registry_service.start(runtime.registry).close)
                from manager import store_workers
                store_workers.bind_seed(db.site_id, cfg, runtime.registry)
                services.callback(store_workers._SEEDS.pop, str(db.site_id), None)
            from manager import store_native
            runtime.reopen = db.reopen
            for app, record in db.all(store_native.KIND).items():
                require(app not in runtime.sources, "store_binding_conflict")
                store_native.attach(runtime, app, record)
            web = server.server_at(db, cfg["port"], bind=runtime.bind)
            target = os.getenv("LOOM_SEED_INSTALL", "").strip()

            def run():
                try:
                    server.serve(db, cfg["port"], server=web, stopping=stopping.is_set)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    stopping.set()

            def bootstrap():
                try:
                    runtime.bootstrap(target)
                except Exception as exc:
                    errors.append(exc)
                    stopping.set()

            http = threading.Thread(target=run, daemon=True)
            try:
                runtime.resume(db)
                if not runtime.issues:
                    runtime.recipes.resume(db, runtime.sources, runtime.issues)
                    if runtime.registry and not runtime.issues:
                        dep = db.get("deployment", deployment_ref(ENV, "registry"), False)
                        if dep and dep.get("state") == "running":
                            runtime.reused.add("registry")
                http.start()
                threading.Thread(target=bootstrap, daemon=True).start()
                while not stopping.wait(.06):
                    for path in queue.glob("*.req"):
                        runtime.process(path)
                    if runtime.ra and runtime.ra.poll() is not None:
                        runtime.ra = None
                        runtime.issues["ra"] = "ra_exited"
                        previous = json.loads(read(root / "status.json")).get("components", {})
                        previous.pop("ra", None)
                        runtime.report(previous)
            finally:
                stopping.set()
                save(root / "status.json", dict(state="stopped"))
                runtime.recipes.close()
                runtime.stop_ra()
                if http.is_alive():
                    http.join(timeout=10)
                web.server_close()
            if errors:
                raise errors[0]


def main():
    if sys.argv[1:2] == ["adapter"]:
        return adapter(Path(sys.argv[2]), sys.argv[3])
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    cfg = json.loads(read(args.config))
    recipes = os.getenv("LOOM_LOCAL_RECIPES")
    if recipes:
        cfg["recipes"] = recipes
    serve(args.root.absolute(), cfg, stop)


if __name__ == "__main__":
    main()
