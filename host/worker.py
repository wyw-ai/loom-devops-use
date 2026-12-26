"""One immutable generation. Never import the bootstrap copy of the manager here."""
from contextlib import closing
import hashlib
from io import BytesIO
import os
from pathlib import Path
import signal
import sys
import threading
from tempfile import TemporaryDirectory
from zipfile import ZipFile

if os.environ.get("LOOM_MANAGER_WIREGUARD") == "1":
    # Use the fixed host's helper before loading a release or starting threads.
    # Workloads, FRP and ordinary worker subprocesses inherit no network grant.
    import runpy
    runtime = Path(__file__).resolve().parents[1] / "providers/edge_runtime.py"
    runpy.run_path(str(runtime))["manager_caps"](False)

home, digest, port = sys.argv[1:]
home = Path(home)
# The stable host checked names, sizes and approval before starting this process.
# Verify the very bytes we extract, never re-open by path after validation.
data = (home / "packages" / (digest + ".zip")).read_bytes()
if hashlib.sha256(data).hexdigest() != digest:
    raise RuntimeError("package_changed")
native = os.environ.get("LOOM_NATIVE_SITE")
generation = TemporaryDirectory(dir=None if native else "/run/loom-releases")
if native and os.getenv("LOOM_NATIVE_LIB"):
    sys.path.insert(0, os.environ["LOOM_NATIVE_LIB"])
with ZipFile(BytesIO(data)) as archive:
    archive.extractall(generation.name)
del data
sys.path.insert(0, generation.name)

from manager.state import Store
from web.server import server_at, serve


node = os.getenv("LOOM_NODE")
local = home / node if native else Path("/node") if node else home


def active():
    if native and not (home / "enabled").is_file():
        return False
    return (local / "active").is_file() and (local / "active").read_text("ascii").strip() == digest


shutdown = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: shutdown.set())
signal.signal(signal.SIGINT, lambda *_: shutdown.set())
if native:
    site = Path(native)
    database = os.environ["LOOM_DEVOPS_DATABASE_URL"]
else:
    site = home / "site"
    for name, file in (("CONSOLE", "console.token"), ("AGENT", "oi.token")):
        os.environ["LOOM_DEVOPS_LOCAL_" + name] = (home / file).read_text("ascii").strip()
    database = "postgresql://loom_devops:" + (home / "db.token").read_text("ascii").strip() + "@db:5432/loom_devops"
with generation, closing(Store(site, _url=database)) as db:
    server = server_at(db, int(port))
    server.release = digest
    coordinate = None
    if node:
        import uuid
        # Refuse a candidate with an unloadable executor before switching either role.
        from executor import remote
        from manager import cluster
        from manager.fabric import nodes
        if node not in nodes():
            raise ValueError("unregistered node")
        instance = node + "-" + uuid.uuid4().hex
        server.instance = instance
        coordinate = lambda db: cluster.tick(db, node, instance, digest)
    serve(db, server.server_port, server=server, stopping=shutdown.is_set, active=active,
          coordinate=coordinate)
