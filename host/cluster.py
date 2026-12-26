"""Private Compose bootstrap and executor service, independent of the managed API."""
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading

from host import catalog
from manager import fabric
from sdk.contract import Refusal, require
from start import lock, save

LOCAL = Path("/node")


def seed(home):
    for node in fabric.nodes():
        path = Path("/node-" + node)
        os.chown(path, 10001, 10001)
        path.chmod(0o700)
    if not (home / "bus.token").exists():
        require(not (home / "site").exists(), "missing_peer_key")
        save(home / "bus.token", secrets.token_hex(32))
    os.chown(home / "bus.token", 10001, 10001)


def initialize(home, database, stage, base):
    with lock(home / ".host.lock"), closing(database(home)) as db:
        fabric.initialize(db)
        package = (base / "dist/manager.zip").read_bytes()
        artifact = hashlib.sha256(package).hexdigest()
        if (home / "cluster.json").exists():
            from start import read
            config = read(home / "cluster.json")
            require(config["nodes"] == fabric.nodes() and config["site"] == str(db.site_id),
                    "cluster_identity_changed")
            catalog.check_network(db.base_site())
            artifact = config["initial"]
        else:
            require(not (home / "claimed").exists(), "existing_single_site")
            stage(home, "initial-" + artifact[:12], artifact, package)
            save(home / "cluster.json", dict(nodes=fabric.nodes(), site=str(db.site_id), initial=artifact))
        catalog.claim(db, "initial-" + artifact[:12])


def serve(home, database, command, supervisor, port, *, bind="0.0.0.0", local=LOCAL):
    from start import read
    node = os.environ["LOOM_NODE"]
    config = read(home / "cluster.json")
    require(config["nodes"] == fabric.nodes() and node in config["nodes"], "wrong_member")
    with closing(database(home)) as db:
        require(config["site"] == str(db.site_id), "wrong_site")
        if not os.getenv("LOOM_NATIVE_SITE"):
            catalog.check_network(db.base_site(), runtime=True)
    member = local / "member.json"
    identity = dict(site=config["site"], node=node)
    if member.exists():
        require(read(member) == identity, "wrong_member_volume")
    else:
        require(not (local / "active").exists(), "missing_member_identity")
        save(member, identity)

    @contextmanager
    def gate(artifact, request_id, epoch):
        with closing(database(home)) as db, db.atomic():
            fabric.authorize_target(db, node, request_id, epoch, artifact)
            yield

    with lock(local / ".host.lock"):
        host = supervisor(local, lambda d, p: command(home, d, p), (bind, port), guard=gate)
        host.run(config["initial"])


def execute(home, database, *, local=LOCAL, binary="/opt/loom/loom-devops-bus"):
    target = os.environ["LOOM_NODE"]
    require(target in fabric.nodes(), "unregistered_target")
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    with closing(database(home)) as db:
        env = dict(LOOM_BUS_PG=db._url, LOOM_BUS_SITE=str(db.site_id),
                   LOOM_BUS_NODES=",".join(fabric.nodes()),
                   LOOM_BUS_REDIS=os.environ["LOOM_BUS_REDIS"],
                   LOOM_BUS_KEY=(home / "bus.token").read_text("ascii").strip())
    from host.main import command
    from start import read
    initial = read(home / "cluster.json")["initial"]
    native = os.getenv("LOOM_NATIVE_SITE")
    site = Path(native) if native else None
    worker = Path(__file__).with_name("executor_worker.py")
    child = None
    with lock(local / ".executor.lock"), subprocess.Popen([binary], env=env) as relay:
        try:
            while not stopping.is_set():
                require(relay.poll() is None, "relay_stopped")
                if child is None or child.poll() is not None:
                    if child is not None and child.returncode != 0:
                        stopping.wait(1)
                    if stopping.is_set():
                        break
                    active = local / "active"
                    version = active.read_text("ascii").strip() if active.exists() else initial
                    command(home, version, 0, site=site)  # admission, integrity and archive checks
                    child = subprocess.Popen([sys.executable, "-I", "-B", str(worker),
                                              str(home), str(local), version], stdin=subprocess.DEVNULL)
                stopping.wait(.15)
        finally:
            if child and child.poll() is None:
                child.terminate()
                child.wait()
            relay.terminate()
            try:
                relay.wait(timeout=6)
            except subprocess.TimeoutExpired:
                relay.kill()
