"""Run one admitted Executor generation. Drain at a durable step boundary."""
from contextlib import closing
import hashlib
import io
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import threading
import uuid
from zipfile import ZipFile

home, local = map(Path, sys.argv[1:3])
artifact = sys.argv[3]
node = os.environ["LOOM_NODE"]
native = os.getenv("LOOM_NATIVE_SITE")
stopping = threading.Event()
for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, lambda *_: stopping.set())

data = (home / "packages" / (artifact + ".zip")).read_bytes()
if hashlib.sha256(data).hexdigest() != artifact:
    raise RuntimeError("package_changed")
if native:
    site, url = Path(native), os.environ["LOOM_DEVOPS_DATABASE_URL"]
    if os.getenv("LOOM_NATIVE_LIB"):
        sys.path.insert(0, os.environ["LOOM_NATIVE_LIB"])
else:
    site = home / "site"
    url = "postgresql://loom_devops:" + (home / "db.token").read_text("ascii").strip() + "@db:5432/loom_devops"
    for name, file in (("CONSOLE", "console.token"), ("AGENT", "oi.token")):
        os.environ["LOOM_DEVOPS_LOCAL_" + name] = (home / file).read_text("ascii").strip()

with TemporaryDirectory(dir=None if native else "/run/loom-releases") as generation:
    with ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(generation)
    del data
    sys.path.insert(0, generation)
    from executor import remote
    from manager.state import Store

    if not Path(remote.__file__).is_relative_to(generation):
        raise RuntimeError("executor_generation_mismatch")
    identity = node + "-" + uuid.uuid4().hex
    def heartbeat(store):
        # The provider can spend minutes draining or building. It must not look
        # like a dead executor merely because it is finishing a claimed step.
        try:
            with closing(store.reopen()) as pulse:
                while not stopping.is_set():
                    pulse.db.execute("""
                        INSERT INTO loom_devops.executor_members(site_id,node,instance,artifact,seen_at)
                        VALUES(%s,%s,%s,%s,clock_timestamp())
                        ON CONFLICT(site_id,node) DO UPDATE SET instance=excluded.instance,
                        artifact=excluded.artifact,seen_at=clock_timestamp()""",
                        (pulse.site_id, node, identity, artifact))
                    stopping.wait(.75)
        finally:
            stopping.set()

    with closing(Store(site, _url=url)) as db:
        db.listen()
        monitor = threading.Thread(target=heartbeat, args=(db,), daemon=True)
        monitor.start()
        try:
            while not stopping.is_set():
                pointer = local / "active"
                if pointer.exists() and pointer.read_text("ascii").strip() != artifact:
                    break
                remote.tick(db, node, local, home)
                db.wait_for_work(timeout=.25)
        finally:
            stopping.set()
            monitor.join(timeout=2)
