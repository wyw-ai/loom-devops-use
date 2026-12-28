"""Site-local machine evidence for display only. Never used by dispatch or admission."""
import os
import sys
import time

from executor.host import machine_key
from manager import fabric
from manager.state import now


def local():
    return dict(machine=machine_key(), platform="windows" if os.name == "nt" else sys.platform,
                online=True, last_seen=now())


def register(db, target):
    """The existing supervisor starts a fresh Store before each worker's heartbeat."""
    if (target != os.getenv("LOOM_NODE") or getattr(db, "_machine_node", None) == target
            or time.monotonic() < getattr(db, "_machine_retry", 0)):
        return
    db._machine_retry = time.monotonic() + 1
    info = local()
    with db.atomic():
        # On restart the prior generation can still look live. Require a pulse on
        # this exact node since this generation opened its dispatch connection.
        row = db.db.execute("""
            SELECT instance FROM loom_devops.executor_members
            WHERE site_id=%s AND node=%s AND seen_at > clock_timestamp()-interval '4 seconds'
              AND seen_at >= (SELECT backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid())
            """, (db.site_id, target)).fetchone()
        if not row:
            return
        db.put("executor_machine", target, dict(instance=row[0], machine=info["machine"],
                                                platform=info["platform"]))
    db._machine_node = target


def executors(db):
    """Read configured nodes even before the first pulse or during a rolling upgrade."""
    if not os.getenv("LOOM_CLUSTER_NODES"):
        return {}
    result = {node: dict(machine="", platform="", online=False, last_seen=0) for node in fabric.nodes()}
    if not db.db.execute("SELECT to_regclass('loom_devops.executor_members')").fetchone()[0]:
        return result
    for node, alive, seen, key, platform in db.db.execute("""
        SELECT e.node, e.seen_at > clock_timestamp()-interval '4 seconds',
               (extract(epoch from e.seen_at)*1000)::bigint,
               d.data->>'machine', d.data->>'platform'
        FROM loom_devops.executor_members e LEFT JOIN loom_devops.documents d
          ON d.site_id=e.site_id AND d.kind='executor_machine' AND d.id=e.node
             AND d.data->>'instance'=e.instance
        WHERE e.site_id=%s""", (db.site_id,)):
        if node in result:
            result[node].update(machine=key or "", platform=platform or "", online=alive, last_seen=seen)
    return result
