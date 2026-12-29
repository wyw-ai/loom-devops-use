"""Disposable loopback PostgreSQL + DevOps + native HTTP applications.

Requires LOOM_PG_BIN pointing to a local PostgreSQL installation and psycopg.
Use 'serve --root <new directory outside checkout>', then 'verify --root ...'
and 'stop --root ...'. Add --firefly to verify after deploying that app.
Add --resources to serve for the resource allocation suite with two clusters.
Every start uses an independent cluster. No external manager is contacted.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import py_compile
import re
import secrets
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, HTTPRedirectHandler, build_opener

HERE = Path(__file__).resolve()
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))

# Compiled on demand by the native builder. Each process serves one immutable
# revision and exits as soon as its lease disappears or the harness goes away.
SERVER = r"""
import hashlib,json,os,sys,time
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
port,lease,heartbeat=sys.argv[1:]
report.update(pid=os.getpid(), artifact=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_): pass
    def do_GET(self):
        body=json.dumps(health()).encode()
        self.send_response(200 if self.path in ('/','/health') else 404)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
with HTTPServer(('127.0.0.1',int(port)),Handler) as server:
    server.timeout=.15
    while Path(lease).exists() and time.time()-Path(heartbeat).stat().st_mtime < 90:
        server.handle_request()
"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def get(port):
    url = f"http://127.0.0.1:{int(port)}/health"
    try:
        with build_opener(NoRedirect(), ProxyHandler({})).open(url, timeout=1) as r:
            return json.load(r)
    except OSError:
        return None


def wait(probe, label, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(0.08)
    raise TimeoutError(label)


def adapter(root, target, provider=False):
    """Native provider. No model text is executed or used as a filesystem path."""
    args = json.load(sys.stdin)
    action = args["action"]
    folder = root / "artifacts"
    if action == "build":
        rev = args["revision"]
        if not re.fullmatch(r"[a-z]\d+", rev):
            raise ValueError("bad revision")
        src = root / "sources" / target / rev / "deploy/service.py"
        dest = folder / (secrets.token_hex(6) + ".tmp")
        py_compile.compile(str(src), cfile=str(dest), dfile="service.py", doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        dest.replace(folder / (digest + ".pyc"))
        print(json.dumps(dict(ok=True, digest=digest)))
        return
    port = int(target)
    lease = root / f"{port}.live"
    digest = args["artifact"]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("bad digest")
    if action != "probe":
        lease.unlink(missing_ok=True)
        wait(lambda: not get(port), "stop previous")
        if action in ("stop", "undeploy"):
            print('{"ok":true}')
            return
        if action not in ("apply", "start", "restart"):
            raise ValueError("unexpected action")
        path = folder / (digest + ".pyc")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("artifact mismatch")
        lease.touch()
        env = {k: v for k, v in os.environ.items()
               if k.upper() in ("WINDIR", "SYSTEMROOT", "PATH", "TMP", "TEMP")}
        if provider:
            env["PG_FILE"] = str(root / "business" / "admin")
        elif "database" in args.get("binding_files", {}):
            env["PG_FILE"] = args["binding_files"]["database"]
        with (root / "native.log").open("ab") as log:
            child = subprocess.Popen([sys.executable, "-I", "-B", path, str(port), lease, root / "heartbeat"],
                                     cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            result = wait(lambda: get(port), "start process")
            if result["pid"] != child.pid:
                raise RuntimeError("unexpected listener")
    print(json.dumps(dict(ok=(get(port) or {}).get("artifact") == digest)))


def save(path, data):
    from sdk.contract import compact
    tmp = path.with_suffix(".tmp")
    tmp.write_text(compact(data), encoding="utf8")
    tmp.replace(path)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def postgres(root, stack, *, number=None, password=None):
    pg = Path(os.environ["LOOM_PG_BIN"]).resolve()
    suffix = ".exe" if os.name == "nt" else ""
    password = password or secrets.token_hex(24)
    number = number or port()
    data, pw = root / "pg", root / "init-password"
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("WINDIR", "SYSTEMROOT", "PATH", "TMP", "TEMP", "USERPROFILE", "HOME")}
    options = dict(cwd=root, env=env, check=True, stdout=subprocess.DEVNULL, timeout=45)
    with os.fdopen(os.open(pw, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(password + "\n")
    try:
        subprocess.run([pg / ("initdb" + suffix), "-U", "testdev", "-D", data, "-N", "--no-locale",
                        "-E", "UTF8", "-A", "scram-sha-256", "--pwfile", pw], **options)
    finally:
        pw.unlink(missing_ok=True)
    ctl = [pg / ("pg_ctl" + suffix), "-D", data, "-w"]
    # These disposable clusters never restart or exercise crash durability.
    subprocess.run([*ctl, "-l", root / "pg.log", "-o", f"-F -h 127.0.0.1 -p {number}", "start"], **options)
    stack.callback(subprocess.run, [*ctl, "stop", "-m", "fast"], **options)
    return f"postgresql://testdev:{password}@127.0.0.1:{number}/postgres"


def setup(root, db, resources=None):
    from manager.plan import deployment_ref
    from sdk.contract import ACTION_GROUP
    from sdk.manifest import snapshot

    argv = [sys.executable, "-I", "-B", str(HERE), "adapter", str(root)]
    sources = {}
    (root / "artifacts").mkdir()
    apps = resources.APPS if resources else [
        ("atlas", "east-feed", "r8"), ("atlas", "mirror-feed", "r8"),
        ("juno", "ci-green", "s2"), ("nova", "ci-blue", "s3"), ("firefly", "ci-sunset", "v1")
    ]
    for app, source, current in apps:
        revisions = {}
        previous = {"atlas": ["r5", "r6"], "ledger": ["v1"]}
        for version in [*previous.get(app, []), current]:
            path = root / "sources" / source / version
            deploy = path / "deploy"
            deploy.mkdir(parents=True)
            report = dict(application=app, source=source, version=version)
            doc = dict(version=1, project=app, artifacts=dict(
                app=dict(kind="binary", source="project", build="service.py")),
                units=dict(www=dict(provider="native", artifact="app", ready=["health"])),
                maintenance=dict(on_failure="rollback"))
            service = resources.service(doc) if resources else "def health(): return report\n"
            (deploy / "service.py").write_text(f"report = {report!r}\n" + service + SERVER, encoding="utf8")
            save(deploy / "deployment.yaml", doc)
            if app == "atlas":
                save(deploy / "web.json", doc)
            revisions[version] = dict(path=str(path), digest=snapshot(path))
        sources[source] = dict(project=app, current=current, revisions=revisions,
                               builder=dict(argv=[*argv, source]))
    ports, envs = {}, {}
    slots = resources.SLOTS if resources else [
        ("prod", "web-main", "atlas"), ("prod", "web-canary", "atlas"), ("prod", "web-next", "atlas"),
        ("prod", "worker", "nova"), ("test", "api", "atlas"), ("test", "worker", "nova"),
        ("test", "portal", "juno"), ("test", "light", "firefly")
    ]
    for env, name, app in slots:
        number = port()
        while number in ports.values():
            number = port()
        ports[deployment_ref(env, name)] = number
        slot = dict(project=app, units=dict(www=dict(provider="native", argv=[*argv, str(number)])),
                    checks=dict(health=f"http://127.0.0.1:{number}/health"), wait=5)
        envs.setdefault(env, dict(slots={}))["slots"][name] = slot
    actions = [a for a in ACTION_GROUP if a not in ("remove_project", "prune", "restore", "undeploy")]
    grant = dict(actions=actions, approvals=actions, token_env="RA_SITE_GRANT",
                 projects=list(dict.fromkeys(app for app, _, _ in apps)), environments=list(envs),
                 deployments=list(ports), sources=list(sources), intents=["restart", "start", "stop"])
    if resources:
        resources.configure(root, envs["test"], grant)
    save(db.path / "site.json", dict(version=1, sources=sources, environments=envs, grants=dict(lab=grant)))
    return ports


def seed(db, resources=False):
    from executor.jobs import drain
    from manager.api import call

    def change(action, **args):
        plan = call(db, "lab", "preflight", dict(action=action, input=args))
        if plan["state"] != "ready":
            raise RuntimeError((action, plan.get("code")))
        request = dict(plan_ref=plan["plan_ref"], confirm=True)
        call(db, "lab", action, request)
        drain(db)
        op = call(db, "lab", action, request)
        if op["status"] != "succeeded":
            raise RuntimeError((action, op["status"], op.get("code")))
        return op

    if resources:
        import ra_resources
        return ra_resources.seed(change)
    change("save_project", mode="create", project="atlas", source="east-feed", manifest="deploy/web.json")
    change("save_project", mode="create", project="nova", source="ci-blue")
    first = change("publish", project="atlas", environment="prod", name="web-main", revision="r5")
    change("deploy", project="atlas", environment="prod", name="web-canary", release_id=first["release_id"])
    change("publish", deployment=first["deployment"], revision="r6")


def facts(db, ports, business=None):
    with db.atomic():
        rows = dict(ports=ports, projects=db.all("project"), deployments=db.all("deployment"),
                    releases={k:{n:v[n] for n in ("project","source","revision","manifest","artifacts","digest")}
                              for k,v in db.all("release").items()},
                    operations={k: {n:v.get(n) for n in ("action","project","deployment","release_id","status","code")}
                                for k,v in db.all("operation").items()},
                    plans={k: {n:v.get(n) for n in ("action","project","deployment","args","operation_id")}
                           for k,v in db.all("plan").items()})
        if business:
            rows["allocations"] = {
                k: {n: v.get(n) for n in ("ref", "provider", "consumer", "dependency", "state")}
                for k, v in db.all("allocation").items()}
            rows["databases"] = dict(business.execute(
                "SELECT datname, oid FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'"))
    return rows


def verify(rows, firefly=False):
    seen = []
    for ref, row in rows["deployments"].items():
        if row["state"] != "running":
            continue
        rel = rows["releases"][row["release_id"]]
        number = rows["ports"][ref]
        response = get(number)
        if not response or row["health"] != "healthy" or any((
            response["artifact"] != rel["artifacts"]["app"],
            response["version"] != rel["revision"],
            response["source"] != rel["source"],
            response["application"] != row["project"],
        )):
            raise RuntimeError(("live verification failed", ref))
        print(row["environment"], row["name"], f"http://127.0.0.1:{number}/health", response, flush=True)
        seen.append(row["project"])
    if "allocations" in rows:
        if seen.count("storage") != 1 or seen.count("indexer") != 2:
            raise RuntimeError("missing resource service")
    elif seen.count("atlas") < 2 or (firefly and seen.count("firefly") != 1):
        raise RuntimeError(f"Missing expected service(s): {seen}")


def stop_apps(root):
    for lease in root.glob("*.live"):
        lease.unlink(missing_ok=True)
        wait(lambda: not get(lease.stem), "termination")


def kill(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=10)


def run(root, lifetime, resources=False):
    from manager.state import Store
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if any(root.iterdir()) or root == REPO or REPO in root.parents:
        raise ValueError("use a clean directory outside this repository")
    os.environ.pop("DEEPSEEK_API_KEY", None)
    with ExitStack() as stack:
        os.environ["LOOM_DEVOPS_DATABASE_URL"] = postgres(root, stack)
        grant = root / "grant"
        os.environ["RA_SITE_GRANT"] = secrets.token_hex(32)
        with os.fdopen(os.open(grant, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as f:
            f.write(os.environ["RA_SITE_GRANT"])
        stack.callback(grant.unlink, missing_ok=True)
        db = stack.enter_context(closing(Store(root / "manager")))
        (root / "heartbeat").touch()
        business = None
        if resources:
            import ra_resources
            business = ra_resources.cluster(root, stack, postgres)
            ports = setup(root, db, ra_resources)
        else:
            ports = setup(root, db)
        stack.callback(stop_apps, root)
        seed(db, resources)
        initial = facts(db, ports, business)
        verify(initial)
        save(root / "baseline.json", initial)
        save(root / "facts.json", initial)
        number = port()
        while number in ports.values():
            number = port()
        log = stack.enter_context((root / "manager.log").open("ab"))
        proc = subprocess.Popen([sys.executable, "-u", "-B", REPO / "devops.py", "--state", db.path,
                                 "serve", "--port", str(number)], cwd=REPO, stdout=log, stderr=log)
        stack.callback(kill, proc)
        wait(lambda: (get(number) or {}).get("status") == "ok", "manager startup")
        save(root / "site-access.json", dict(port=number, grant_file=str(grant)))
        stack.callback((root / "site-access.json").unlink, missing_ok=True)
        print("Ready", f"http://127.0.0.1:{number}/", flush=True)
        until = time.monotonic() + lifetime
        current = initial
        while time.monotonic() < until and not (root / "stop").exists():
            if proc.poll() is not None:
                raise RuntimeError("manager exited")
            (root / "heartbeat").touch()
            latest = facts(db, ports, business)
            if latest != current:
                save(root / "facts.json", latest)
                current = latest
            time.sleep(0.4)
        save(root / "facts.json", facts(db, ports, business))


def main():
    if sys.argv[1:2] == ["adapter"]:
        adapter(Path(sys.argv[2]), sys.argv[3], sys.argv[4:] == ["provider"])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "verify", "stop"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--lifetime", type=int, default=3600)
    parser.add_argument("--firefly", action="store_true")
    parser.add_argument("--resources", action="store_true")
    cfg = parser.parse_args()
    root = cfg.root.resolve()
    if cfg.action == "serve":
        run(root, cfg.lifetime, cfg.resources)
    elif cfg.action == "verify":
        verify(json.loads((root / "facts.json").read_text("utf8")), cfg.firefly)
    elif (root / "site-access.json").is_file():
        (root / "stop").touch()
    else:
        raise ValueError("site not active")


if __name__ == "__main__":
    main()
