"""Stateless manager replicas. Every transition below is a short site transaction.

Only the current owner may allocate a step. Ownership transfer rebinds the
existing request, never manufactures a replacement for an uncertain command.
"""
from copy import deepcopy

from executor.jobs import finish, remember, save
from manager import fabric
from manager.plan import recheck
from manager.state import Grant, now
from sdk.contract import Refusal, digest, require


def _seconds(db):
    return db.db.execute("SELECT extract(epoch from clock_timestamp())::float8").fetchone()[0]


def _start(db, op, node, epoch):
    site = db.site()
    plan = db.get("plan", op["plan_ref"])
    grant = Grant(site, op["actor"])
    require(plan["site_hash"] == digest(site), "authority_changed")
    if op["action"] == "healthcheck":
        grant.check("healthcheck", op)
    else:
        recheck(db, site, grant, plan)
    hosts = fabric.nodes()
    own = site.get("self_deployment_ref")
    if op.get("deployment") and op.get("project") == site.get("sources", {}).get("devops", {}).get("project"):
        require(own, "self_deployment_ref_required")
    if not own or op.get("deployment") != own:
        # Ordinary deployments stay pinned to their own host and data.
        env = site.get("environments", {}).get(op.get("environment"), {})
        target = env.get("executor", hosts[0] if not op.get("environment") else None)
        require(target in hosts, "executor_binding_required")
        op["rollout"] = dict(remaining=[target], done=[], verb="job", artifact="")
    else:
        require(op["project"] == site.get("sources", {}).get("devops", {}).get("project")
                and op["project"] in ("devops", "devops-manager") and op["action"] in
                ("publish", "deploy", "rollback", "healthcheck"), "unsupported_self_change")
        previous = db.get("deployment", own, False)
        before = db.get("release", previous["release_id"])["artifacts"]["manager"] if previous else ""
        probe = op["action"] == "healthcheck"
        if probe:
            artifact = before
        else:
            candidate = plan["bound"]["candidate"]
            require(candidate["source"] == "devops" and not plan["bound"].get("network")
                    and not plan["bound"].get("entry_change")
                    and not plan["bound"]["deployed"]["bindings"], "unsupported_self_change")
            artifact = site["sources"]["devops"]["revisions"][candidate["revision"]]["artifact"]
            require(candidate.get("artifacts", {"manager": artifact}) == {"manager": artifact},
                    "package_changed")
        # Update the peer first. Keep this order frozen across elections.
        op["rollout"] = dict(remaining=[h for h in hosts if h != node] + [node],
                             done=[], verb="probe" if probe else "switch",
                             artifact=artifact, baseline=before)
        op["status"] = "running"
    save(db, op, "coordinating", owner=node, epoch=epoch)


def _send(db, op, node, epoch):
    roll = op["rollout"]
    target = roll["remaining"][0]
    oid = op["operation_id"]
    key = "step-" + digest([oid, target, roll["verb"]])
    db.db.execute("""
        INSERT INTO loom_devops.dispatch(site_id,request_id,operation_id,target,artifact,verb,owner,epoch)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        (db.site_id, key, oid, target, roll["artifact"], roll["verb"], node, epoch))
    fabric.emit(db, "command", "manager", "executor-" + target, key,
                dict(operation_id=oid, target=target, verb=roll["verb"], artifact=roll["artifact"]))
    roll["request"] = key
    save(db, op, "dispatched", owner=node, epoch=epoch, target=target, request_id=key)


def _committed(db, op):
    roll = op["rollout"]
    if roll["verb"] == "restore":
        return finish(db, op, "failed", code="candidate_failed", recovery="restored")
    if roll["verb"] == "probe":
        return finish(db, op, "succeeded", health="healthy")
    plan = db.get("plan", op["plan_ref"])
    deployed = plan["bound"]["deployed"]
    candidate = deepcopy(plan["bound"]["candidate"])
    if op["action"] == "publish":
        candidate["artifacts"] = {"manager": roll["artifact"]}
        rid = "rel-" + digest(candidate)[:32]
        existing = db.get("release", rid, False)
        if not existing:
            db.put("release", rid, dict(candidate, release_id=rid, created=now()))
        else:
            require(existing["artifacts"] == candidate["artifacts"] and not existing.get("pruned"),
                    "release_conflict")
    else:
        rid = candidate["release_id"]
    if deployed.get("release_id") and deployed["release_id"] != rid:
        deployed["previous"] = deployed["release_id"]
    op["release_id"] = rid
    deployed.update(release_id=rid, version=candidate["revision"], health="healthy",
                    state="running", members=list(roll["done"]))
    deployed["versions"][rid] = deployed["bindings"]
    remember(db, op, deployed)


def _advance(db, op, node, epoch):
    if "rollout" not in op:
        require(op["status"] == "queued", "legacy_operation_unresolved")
        _start(db, op, node, epoch)
    roll = op["rollout"]
    key = roll.get("request")
    if not key:
        if _seconds(db) < roll.get("resume_after", 0):
            return
        if roll["verb"] == "switch" and roll["done"]:
            # No new batch until the prior generation is still serving after observation.
            count = db.db.execute("""
                SELECT count(*) FROM loom_devops.members WHERE site_id=%s AND node=ANY(%s)
                 AND artifact=%s AND seen_at>clock_timestamp()-interval '2 seconds'""",
                (db.site_id, roll["done"], roll["artifact"])).fetchone()[0]
            if count != len(roll["done"]):
                require(_seconds(db) < roll["resume_after"] + 60, "peer_unconfirmed")
                return
        _send(db, op, node, epoch)
        return
    # Reroute authority only. Both the original payload and target remain fixed.
    row = db.db.execute("""
        UPDATE loom_devops.dispatch SET owner=%s,epoch=%s
        WHERE site_id=%s AND request_id=%s AND settled_at IS NULL
        RETURNING target, deadline<=clock_timestamp()""", (node, epoch, db.site_id, key)).fetchone()
    require(row and row[0] == roll["remaining"][0], "dispatch_conflict")
    receipt = db.db.execute("""
        SELECT i.payload,x.status FROM loom_devops.bus_inbox i
        JOIN loom_devops.executions x USING(site_id,request_id)
        WHERE i.site_id=%s AND i.recipient='manager' AND i.sender=%s AND i.request_id=%s
          AND i.kind='receipt'""", (db.site_id, "executor-" + row[0], key)).fetchone()
    if not receipt:
        require(not row[1], "receipt_overdue")
        return
    result, status = receipt
    require(result == dict(operation_id=op["operation_id"], target=row[0],
                           artifact=roll["artifact"], status=status), "receipt_conflict")
    db.db.execute("""UPDATE loom_devops.dispatch SET settled_at=clock_timestamp()
                      WHERE site_id=%s AND request_id=%s""", (db.site_id, key))
    roll.pop("request")
    target = roll["remaining"].pop(0)
    save(db, op, "receipt", target=target, owner=node, epoch=epoch, result=status, request_id=key)
    if roll["verb"] == "job":
        outcome = op.pop("executor_result", {"status": "unknown", "code": "missing_result"})
        require(status == outcome["status"] or status == "unknown", "job_conflict")
        return finish(db, op, **outcome)
    if status != "succeeded":
        if status == "unknown" or roll["verb"] == "restore":
            return finish(db, op, "unknown", code="verification_failed")
        if roll["verb"] == "probe" or not roll["baseline"]:
            return finish(db, op, "failed", code="replica_unhealthy")
        if not roll["done"]:
            return finish(db, op, "failed", code="candidate_failed", recovery="restored")
        roll.update(remaining=list(reversed(roll["done"])), done=[], verb="restore",
                    artifact=roll["baseline"])
        return save(db, op, "recovering")
    roll["done"].append(target)
    if not roll["remaining"]:
        return _committed(db, op)
    if roll["verb"] == "switch":
        roll["resume_after"] = _seconds(db) + (5 if roll["baseline"] else 0)
    save(db, op, "verified_replica", target=target)


def tick(db, node, instance, artifact):
    with db.atomic():
        db.db.execute("""
            INSERT INTO loom_devops.members(site_id,node,instance,artifact,seen_at)
            VALUES(%s,%s,%s,%s,clock_timestamp())
            ON CONFLICT(site_id,node) DO UPDATE SET instance=excluded.instance,
            artifact=excluded.artifact, seen_at=clock_timestamp()""", (db.site_id,node,instance,artifact))
        epoch = fabric.elected(db, node, instance)
        if epoch is None:
            return
        for op in reversed(db.pending().values()):
            if op["status"] not in ("queued", "running"):
                continue
            try:
                with db.db.transaction():
                    _advance(db, op, node, epoch)
            except Refusal as error:
                op = db.get("operation", op["operation_id"])
                op.get("rollout", {}).pop("request", None)
                finish(db, op, "unknown" if "rollout" in op else "failed", code=error.code)
        require(fabric.current(db, node, epoch), "lease_lost")
