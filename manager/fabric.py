"""PostgreSQL boundary between the site journal and the embedded Loom Core peer."""
import os
import re

from sdk.contract import compact, digest, require

EXECUTOR_MEMBERS = """
CREATE TABLE IF NOT EXISTS loom_devops.executor_members (
    site_id uuid NOT NULL, node text NOT NULL, instance text NOT NULL, artifact text NOT NULL,
    seen_at timestamptz NOT NULL, PRIMARY KEY(site_id,node)
);
"""

SCHEMA = EXECUTOR_MEMBERS + """
CREATE TABLE IF NOT EXISTS loom_devops.bus_outbox (
    site_id uuid NOT NULL REFERENCES loom_devops.sites(id),
    id text NOT NULL, sender text NOT NULL, recipient text NOT NULL,
    kind text NOT NULL, request_id text NOT NULL, payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    sent_at timestamptz, raw bytea, PRIMARY KEY(site_id,id)
);
CREATE TABLE IF NOT EXISTS loom_devops.bus_inbox (
    site_id uuid NOT NULL REFERENCES loom_devops.sites(id),
    id text NOT NULL, sender text NOT NULL, recipient text NOT NULL,
    kind text NOT NULL, request_id text NOT NULL, payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(site_id,id)
);
ALTER TABLE loom_devops.bus_outbox ADD COLUMN IF NOT EXISTS retry_at timestamptz;
CREATE INDEX IF NOT EXISTS bus_retry ON loom_devops.bus_outbox(site_id,retry_at NULLS FIRST,created_at,id);
CREATE UNIQUE INDEX IF NOT EXISTS bus_pair ON loom_devops.bus_outbox(site_id,request_id,kind)
    WHERE kind IN ('command','receipt');
CREATE INDEX IF NOT EXISTS bus_inbound ON loom_devops.bus_inbox(site_id,recipient,kind,request_id);
CREATE TABLE IF NOT EXISTS loom_devops.members (
    site_id uuid NOT NULL, node text NOT NULL, instance text NOT NULL, artifact text NOT NULL,
    seen_at timestamptz NOT NULL, PRIMARY KEY(site_id,node)
);
CREATE TABLE IF NOT EXISTS loom_devops.coordinator (
    site_id uuid PRIMARY KEY REFERENCES loom_devops.sites(id),
    instance text NOT NULL, node text NOT NULL, epoch bigint NOT NULL, expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS loom_devops.dispatch (
    site_id uuid NOT NULL, request_id text NOT NULL, operation_id text NOT NULL,
    target text NOT NULL, artifact text NOT NULL, verb text NOT NULL,
    owner text NOT NULL, epoch bigint NOT NULL,
    deadline timestamptz NOT NULL DEFAULT clock_timestamp()+interval '10 minutes',
    settled_at timestamptz, PRIMARY KEY(site_id,request_id)
);
CREATE INDEX IF NOT EXISTS dispatch_target ON loom_devops.dispatch(site_id,target) WHERE settled_at IS NULL;
CREATE TABLE IF NOT EXISTS loom_devops.executions (
    site_id uuid NOT NULL, request_id text NOT NULL, operation_id text NOT NULL,
    target text NOT NULL, artifact text NOT NULL, owner text NOT NULL, epoch bigint NOT NULL,
    attempts int NOT NULL DEFAULT 1, status text NOT NULL, activated boolean NOT NULL DEFAULT false,
    PRIMARY KEY(site_id,request_id),
    FOREIGN KEY(site_id,request_id) REFERENCES loom_devops.dispatch(site_id,request_id)
);
CREATE TABLE IF NOT EXISTS loom_devops.target_fence (
    site_id uuid NOT NULL, target text NOT NULL, epoch bigint NOT NULL, PRIMARY KEY(site_id,target)
);
"""


def initialize(db):
    with db.atomic():
        db.db.execute(SCHEMA)


def nodes(*, configured=None):
    values = os.environ["LOOM_CLUSTER_NODES"].split(",") if configured is None else configured
    require(2 <= len(values) <= 32 and len(values) == len(set(values))
            and all(re.fullmatch(r"[a-z][a-z0-9-]{0,39}", v) for v in values), "bad_cluster")
    return values


def executor_pool(env, *, configured=None):
    """The operator alone binds executors with equivalent access to the target."""
    pool = env.get("executors", [env.get("executor")])
    require(isinstance(pool, list) and pool and all(isinstance(n, str) for n in pool)
            and len(pool) == len(set(pool)) and set(pool) <= set(nodes(configured=configured))
            and not ("executors" in env and "executor" in env), "executor_binding_required")
    return pool


def live_executors(db, pool):
    rows = db.db.execute("""
        SELECT node FROM loom_devops.executor_members WHERE site_id=%s AND node=ANY(%s)
        AND seen_at > clock_timestamp()-interval '4 seconds'""", (db.site_id, pool))
    return {row[0] for row in rows}


def members(db, *, configured=None):
    """Return only node identities, health and digests, never local addresses."""
    result = {node: dict(node=node) for node in nodes(configured=configured)}
    for role, table in (("manager", "members"), ("executor", "executor_members")):
        for node, artifact, alive in db.db.execute(
            f"SELECT node,artifact,seen_at>clock_timestamp()-interval '4 seconds' "
            f"FROM loom_devops.{table} WHERE site_id=%s", (db.site_id,)
        ):
            if node in result:
                result[node][role] = dict(artifact=artifact, ready=alive)
    row = db.db.execute("SELECT node,epoch FROM loom_devops.coordinator WHERE site_id=%s "
                        "AND expires_at>clock_timestamp()", (db.site_id,)).fetchone()
    if row and row[0] in result:
        result[row[0]]["epoch"] = row[1]
    return list(result.values())


def emit(db, kind, sender, recipient, request_id, payload):
    """Never commit a state transition separately from its deliverable fact."""
    require(db.in_transaction, "bus_outside_transaction")
    mid = kind + "-" + digest([str(db.site_id), sender, recipient, request_id])
    row = db.db.execute("""
        INSERT INTO loom_devops.bus_outbox AS o(site_id,id,sender,recipient,kind,request_id,payload)
        VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)
        ON CONFLICT(site_id,id) DO UPDATE SET id=o.id WHERE o.payload=excluded.payload
        RETURNING id""", (db.site_id, mid, sender, recipient, kind, request_id, compact(payload))).fetchone()
    require(row, "bus_payload_conflict")


def fact(db, op):
    status = op["status"]
    if status in ("queued", "succeeded", "failed", "unknown", "waiting"):
        key = op["operation_id"]
        emit(db, "event", "manager", "observer", key + "-" + status,
             dict(operation_id=key, status=status, action=op["action"]))


def elected(db, node, instance):
    """A process coming back after expiry always needs a new epoch."""
    require(db.in_transaction, "lease_outside_transaction")
    result = db.db.execute("""
        INSERT INTO loom_devops.coordinator AS c(site_id,instance,node,epoch,expires_at)
        VALUES (%s,%s,%s,1,clock_timestamp()+interval '3 seconds')
        ON CONFLICT(site_id) DO UPDATE SET instance=excluded.instance,node=excluded.node,
          epoch=c.epoch + CASE WHEN c.expires_at > clock_timestamp() THEN 0 ELSE 1 END,
          expires_at=clock_timestamp()+interval '3 seconds'
        WHERE (c.instance=excluded.instance AND c.node=excluded.node) OR c.expires_at<=clock_timestamp()
        RETURNING epoch""", (db.site_id, instance, node)).fetchone()
    return result[0] if result else None


def current(db, node, epoch):
    require(db.in_transaction, "lease_outside_transaction")
    return bool(db.db.execute("""
        SELECT 1 FROM loom_devops.coordinator WHERE site_id=%s AND node=%s AND epoch=%s
        AND expires_at>clock_timestamp() FOR SHARE""", (db.site_id, node, epoch)).fetchone())


def authorize_target(db, target, request_id, epoch, artifact):
    """Last check at the physical writer, held across the atomic pointer change."""
    require(db.in_transaction, "lease_outside_transaction")
    args = (db.site_id, request_id, target, epoch, artifact)
    row = db.db.execute("""
        SELECT d.owner,d.operation_id FROM loom_devops.dispatch d
        JOIN loom_devops.executions x USING(site_id,request_id)
        WHERE d.site_id=%s AND d.request_id=%s AND d.target=%s AND d.epoch=%s AND d.artifact=%s
        AND d.verb IN ('switch','restore') AND d.settled_at IS NULL AND d.deadline>clock_timestamp()
        AND x.epoch=d.epoch AND x.status='running' AND NOT x.activated FOR UPDATE""", args).fetchone()
    require(row and current(db, row[0], epoch), "stale_dispatch")
    op = db.get("operation", row[1])
    plan = db.get("plan", op["plan_ref"])
    require(op["status"] == "running" and op["rollout"]["request"] == request_id
            and digest(db.site()) == plan["site_hash"], "authority_changed")
    fence = db.db.execute("""
        INSERT INTO loom_devops.target_fence AS f(site_id,target,epoch) VALUES (%s,%s,%s)
        ON CONFLICT(site_id,target) DO UPDATE SET epoch=excluded.epoch
        WHERE f.epoch<=excluded.epoch RETURNING epoch""", (db.site_id, target, epoch)).fetchone()
    require(fence, "stale_generation")
    db.db.execute("UPDATE loom_devops.executions SET activated=true WHERE site_id=%s AND request_id=%s",
                  (db.site_id, request_id))
