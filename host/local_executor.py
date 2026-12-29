"""Membership for the single-writer executor embedded in a standard installation.

The HTTP server already runs executor.jobs.drain. Register *that* worker, rather
than starting a second claimant or enrolling the host via a network invitation.
"""
from contextlib import closing
import platform
import shutil
import threading
import uuid

import psycopg

from manager import fabric, machine
from sdk.contract import digest


def _available(spec):
    argv = spec.get("argv")
    return (isinstance(argv, list) and argv and isinstance(argv[0], str)
            and bool(shutil.which(argv[0])))


def describe(site, environment):
    """Only configured native adapters count. A Docker CLI does not imply a daemon."""
    slots = site["environments"][environment].get("slots", {})
    projects = {slot["project"] for slot in slots.values() if slot.get("units") and
                all(unit.get("provider") == "native" and _available(unit)
                    for unit in slot["units"].values())}
    builds = any(source.get("project") in projects and _available(source.get("builder") or {})
                 for source in site.get("sources", {}).values())
    arch = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)
    info = machine.local()
    return dict(environment=environment, machine=info["machine"], platform=info["platform"],
                arch=arch, tools=["python"] + [tool for tool in ("git", "go", "cargo", "node")
                                              if shutil.which(tool)],
                capabilities=(["native", "deploy"] if projects else []) + (["build"] if builds else []))


class LocalExecutor:
    def __init__(self, db, site):
        environment = machine.local_environment(site)
        if not environment:
            raise ValueError("Missing local executor environment")
        info = describe(site, environment)
        self.instance = uuid.uuid4().hex
        self.reopen = db.reopen
        self.connected = threading.Event()
        # The site directory and its admission policy remain immutable. Existing
        # deployments and registered remote machines are never moved on restart.
        with db.atomic():
            db.db.execute(fabric.EXECUTOR_MEMBERS)
            db.put("executor_machine", "local", dict(info, instance=self.instance))
            db.db.execute("""
                INSERT INTO loom_devops.executor_members(site_id,node,instance,artifact,seen_at)
                VALUES(%s,'local',%s,%s,to_timestamp(0))
                ON CONFLICT(site_id,node) DO UPDATE SET instance=excluded.instance,
                artifact=excluded.artifact,seen_at=excluded.seen_at""",
                (db.site_id, self.instance, digest(info)))

    def pulse(self, db):
        # A previous worker cannot overwrite the new generation's observation.
        return db.db.execute("""
            UPDATE loom_devops.executor_members SET seen_at=clock_timestamp()
            WHERE site_id=%s AND node='local' AND instance=%s""",
            (db.site_id, self.instance)).rowcount == 1

    def monitor(self, worker, done, active):
        # An apply/build may outlive many heartbeat intervals. Never reuse the
        # transaction or connection currently held by that operation.
        while worker.is_alive() and not done.is_set():
            try:
                with closing(self.reopen()) as db:
                    while worker.is_alive() and not done.is_set():
                        if self.connected.is_set() and active() and not self.pulse(db):
                            return
                        done.wait(.75)
            except psycopg.Error:
                done.wait(1)
