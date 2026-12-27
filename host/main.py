"""Fixed Compose host. It can start only packages explicitly admitted by the operator."""
from contextlib import closing
import hashlib
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import sys
from tempfile import TemporaryDirectory
import threading
import time
from zipfile import ZipFile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from host import catalog
from host.supervisor import Supervisor
from manager.state import Store
from sdk.contract import Refusal, compact, label, require
from start import lock, read, save, exchange

HOME = Path("/state")
PORT = 8850
LIMIT = 32 << 20


def seed(home, keys):
    # The database's bootstrap superuser credential is never mounted in devops.
    os.umask(0o077)
    if not (keys / "ready").exists():
        require(not (home / "site").exists(), "missing_database_bootstrap")
        for folder, name in ((keys, "admin.txt"), (home, "db.token"),
                             (home, "console.token"), (home, "oi.token")):
            if not (folder / name).exists():
                save(folder / name, secrets.token_hex(32))
        password = (home / "db.token").read_text("ascii")
        require(re.fullmatch("[0-9a-f]{64}", password), "invalid_bootstrap")
        save(keys / "01-site.sql",
             "CREATE ROLE loom_devops LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '" +
             password + "';\nGRANT CONNECT,CREATE ON DATABASE loom_devops TO loom_devops;\n")
        save(keys / "ready", "1")
    for file in ("admin.txt", "01-site.sql"):
        (keys / file).chmod(0o444)
    keys.chmod(0o755)
    for item in (home, home / "db.token", home / "console.token", home / "oi.token"):
        require(not item.is_symlink(), "invalid_bootstrap")
        os.chown(item, 10001, 10001)
    home.chmod(0o700)


def validate_archive(data):
    require(0 < len(data) <= LIMIT, "invalid_package")
    with ZipFile(BytesIO(data)) as package:
        names = set()
        total = 0
        for info in package.infolist():
            name = info.filename
            total += info.file_size
            require(total <= 96 << 20 and len(names) < 1024 and name not in names and
                    re.fullmatch(r"[a-zA-Z0-9_./-]+", name) and not name.startswith("/") and
                    not any(part in ("", ".", "..") for part in name.split("/")) and
                    (info.external_attr >> 16) & 0o170000 in (0, 0o100000), "invalid_package")
            names.add(name)
            body = package.read(info)
            if name == "requirements.txt":
                # During a rolling host upgrade the active and rollback packages
                # can both require fewer pins. Never install from a candidate.
                installed = (BASE / name).read_bytes().splitlines()
                requested = body.splitlines()
                require(requested and all(line and line in installed for line in requested)
                        and len(set(requested)) == len(requested), "host_upgrade_required")
        if os.getenv("LOOM_CLUSTER_NODES"):
            require("executor/remote.py" in names, "invalid_package")
        require({"web/server.py", "web/index.html", "manager/state.py", "manager/api.py",
                 "executor/jobs.py", "sdk/contract.py", "requirements.txt"} <= names, "invalid_package")


def stage(home, version, digest, data, *, install=None):
    label(version)
    require(hashlib.sha256(data).hexdigest() == digest, "package_digest_mismatch")
    validate_archive(data)
    root = home / "packages"
    root.mkdir(exist_ok=True)
    target = root / (digest + ".zip")
    with lock(home / ".stage.lock"):
        if not target.exists():
            with TemporaryDirectory(dir=root) as tmp:
                file = Path(tmp) / "upload"
                file.write_bytes(data)
                file.chmod(0o400)
                file.replace(target)
        (install or catalog.install)(home, version, digest)
    return dict(application="devops", version=version, artifact=digest, state="registered")


def command(home, digest, port, *, site=None):
    require(re.fullmatch("[0-9a-f]{64}", digest), "invalid_artifact")
    revisions = read((site or home / "site") / "site.json")["sources"]["devops"]["revisions"]
    require(any(r["artifact"] == digest for r in revisions.values()), "not_approved")
    data = (home / "packages" / (digest + ".zip")).read_bytes()
    require(hashlib.sha256(data).hexdigest() == digest, "package_digest_mismatch")
    validate_archive(data)
    return [sys.executable, "-I", "-B", str(BASE / "host/worker.py"), str(home), digest, str(port)]


def database(home):
    return Store(home / "site", _url="postgresql://loom_devops:" +
                 (home / "db.token").read_text("ascii").strip() + "@db:5432/loom_devops")


def status(home):
    health = exchange(PORT, "/health")
    node = os.getenv("LOOM_NODE")
    local = Path("/node") if node else home
    require(health["status"] == "ok" and health["worker"] == "alive" and
            health["release"] == (local / "active").read_text("ascii").strip(), "not_ready")
    if node:
        with closing(database(home)) as db:
            require(db.get("deployment", catalog.DEPLOYMENT, False), "bootstrap_pending")
    else:
        require((home / "claimed").is_file(), "bootstrap_pending")
    return health


def claim_when_ready(host, home, initial):
    try:
        until = time.monotonic() + 110
        while not host.current and time.monotonic() < until:
            time.sleep(.1)
        require(host.current, "manager_unavailable")
        with closing(database(home)) as db:
            op = catalog.claim(db, initial)
            while op and time.monotonic() < until:
                state = db.get("operation", op)["status"]
                if state == "succeeded":
                    break
                require(state in ("running", "queued"), "initial_release_failed")
                time.sleep(.2)
            require(time.monotonic() < until, "bootstrap_timeout")
            save(home / "claimed", str(db.site_id))
    except Exception as exc:
        print("Bootstrap failed", getattr(exc, "code", type(exc).__name__), flush=True)
        host.stop()


def run(home):
    with lock(home / ".host.lock"):
        (home / "claimed").unlink(missing_ok=True)
        if (home / "site/site.json").exists():
            require((home / "site/site.id").is_file(), "site_identity_missing")
        with closing(database(home)):
            pass
        package = (BASE / "dist/manager.zip").read_bytes()
        digest = hashlib.sha256(package).hexdigest()
        initial = "initial-" + digest[:12]
        stage(home, initial, digest, package)
        catalog.check_network(read(home / "site/site.json"), runtime=True)
        host = Supervisor(home, lambda d, port: command(home, d, port), ("0.0.0.0", PORT))
        claim = threading.Thread(target=claim_when_ready, args=(host, home, initial), daemon=True)
        claim.start()
        host.run(digest)
        require((home / "claimed").exists(), "bootstrap_incomplete")


def call(action, **values):
    from sdk.generate import TOOLS
    require(action in TOOLS, "invalid_action")
    return exchange(PORT, "/v1/call", dict(action="interaction." + action,
                    input=values, request_id=secrets.token_hex(16)),
                    (HOME / "oi.token").read_text("ascii").strip())


def change(intent, version, digest):
    # This is an ordinary client of the published actions, never a request
    # to supervisor.control. Retrying an already applied bundle is a read.
    before = status(HOME)["release"]
    deployed = call("inspect", deployment=catalog.DEPLOYMENT)
    if deployed["version"] == version and digest == before:
        return dict(status="succeeded", reused=True, version=version, artifact=before)
    rows = call("options", intent=intent, application="devops", environment="local", limit=50)
    selected = [r for r in rows["items"] if r["deployment"] == catalog.DEPLOYMENT and
                (version in r["revisions"] if intent == "update" else r["revision"] == version)]
    require(len(selected) == 1 and not rows.get("cursor"), "target_not_unique")
    inputs = dict(ref=selected[0]["ref"])
    if intent == "update":
        inputs["revision"] = version
    plan = call("preview", **inputs)
    require(plan.get("state") == "ready" and plan["approval"] == "approved" and
            plan["target"]["deployment"] == catalog.DEPLOYMENT, "approval_required")
    op = call("apply", plan_ref=plan["plan_ref"], confirm=True)
    key = op["operation_id"]
    print(compact(dict(operation_id=key, plan_ref=plan["plan_ref"])), file=sys.stderr, flush=True)
    until = time.monotonic() + 110
    while time.monotonic() < until:
        result = call("get_operation", operation_id=key)
        if result["status"] not in ("queued", "running"):
            require(result["status"] == "succeeded", "operation_" + result["status"])
            actual = call("inspect", deployment=catalog.DEPLOYMENT)
            require(actual["version"] == version and actual["health"] == "healthy"
                    and status(HOME)["release"] == digest, "release_not_verified")
            return dict(status="succeeded", operation_id=key, before=before, artifact=digest,
                        version=version, release_id=actual["release_id"])
        time.sleep(.15)
    raise Refusal("operation_pending")


def main(args):
    os.umask(0o077)
    clustered = os.getenv("LOOM_CLUSTER_NODES")
    if clustered:
        from host import cluster
    if args == ["seed"]:
        seed(HOME, Path("/keys"))
        if clustered:
            cluster.seed(HOME)
    elif clustered and args == ["initialize"]:
        cluster.initialize(HOME, database, stage, BASE)
    elif clustered and args == ["executor"]:
        cluster.execute(HOME, database)
    elif args == ["serve"]:
        if clustered:
            cluster.serve(HOME, database, command, Supervisor, PORT)
        else:
            run(HOME)
    elif args == ["status"]:
        return status(HOME)
    elif len(args) == 3 and args[0] in ("stage", "update"):
        result = stage(HOME, args[1], args[2], sys.stdin.buffer.read(LIMIT + 1))
        return result if args[0] == "stage" else change("update", args[1], args[2])
    elif len(args) == 2 and args[0] == "rollback":
        revision = read(HOME / "site/site.json")["sources"]["devops"]["revisions"].get(args[1])
        require(revision, "unknown_revision")
        return change("rollback", args[1], revision["artifact"])
    elif len(args) == 2 and args[0] == "call":
        return call(args[1], **json.loads(sys.stdin.buffer.read(262144) or "{}"))
    else:
        raise Refusal("expected_seed_serve_status_stage_update_rollback_or_call")


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
        if result is not None:
            print(compact(result))
    except Exception as exc:
        print(compact(dict(status="blocked", code=getattr(exc, "code", type(exc).__name__))))
        sys.exit(1)
