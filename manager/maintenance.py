"""Periodic work follows the same ACL and plan checks as interactive requests."""

from datetime import datetime, timezone

from executor.jobs import drain, observed_slot
from manager.api import call
from manager.plan import active as active_deployments, source_identity
from manager.state import Grant, now
from sdk.contract import Refusal, digest, require


def submit(db, actor, action, *, expected_snapshot=None, **params):
    pre = call(db, actor, "preflight", dict(action=action, input=params))
    require(
        pre["state"] == "ready" and pre["approval"] == "approved",
        pre.get("code", "maintenance_denied"),
    )
    if expected_snapshot is not None:
        plan = db.get("plan", pre["plan_ref"])
        require(source_identity(plan["bound"]["candidate"]) == expected_snapshot, "stale_plan")
    return call(db, actor, action, dict(plan_ref=pre["plan_ref"], confirm=True))


def observe(db, dep, cfg, *, active=lambda: True):
    actor = cfg["actor"]
    require(not actor.startswith("@"), "invalid_grant")
    ref = dep["deployment"]
    site = db.site()
    Grant(site, actor).check("healthcheck", dep)
    interval = max(10, int(cfg["seconds"]))
    slot = now() // (1000 * interval)
    with db.atomic():
        if not active():
            return
        watch = db.get("monitor", ref, False) or {}
        # An unqualified version cannot safely exclude a particular artifact.
        # Stop this monitor for review without taking down the other deployments.
        quarantine = watch.get("quarantine", [])
        require(isinstance(quarantine, list) and all(
            isinstance(item, dict) and {"source", "revision", "digest", "manifest", "release_id"} <= item.keys()
            for item in quarantine
        ), "invalid_quarantine")
        watch["quarantine"] = quarantine
        if watch.get("revision") != dep["release_id"]:
            watch = dict(
                revision=dep["release_id"],
                failures=0,
                quarantine=watch.get("quarantine", []),
            )
        if watch.get("slot", -1) >= slot or watch.get("paused"):
            return
        watch["slot"] = slot
        db.put("monitor", ref, watch)
    args = dict(deployment=ref)
    if watch.get("incident"):
        args["incident"] = watch["incident"]
    op = call(db, actor, "healthcheck", args, "watch:" + digest([ref, slot]))
    drain(db, active=active)
    if not active():
        return
    result = call(db, actor, "get_operation", dict(operation_id=op["operation_id"]))
    current = db.get("deployment", ref)
    if current["release_id"] != dep["release_id"] or current["state"] != "running":
        return
    if observed_slot(site, current):
        # An observed container can be monitored, never rolled back or updated
        # from a probe. Keep the monitor's own alert for a later successful check.
        if result["status"] in ("failed", "succeeded"):
            watch.update(failures=0, incident=None if result["status"] == "succeeded"
                         else result.get("incident", watch.get("incident")))
            db.put("monitor", ref, watch)
        return
    if result["status"] == "failed":
        watch.update(failures=watch["failures"] + 1, incident=result.get("incident"))
        db.put("monitor", ref, watch)
        if watch["failures"] >= max(2, int(cfg.get("threshold", 2))):
            if (
                dep["policy"].get("on_failure") == "rollback"
                and cfg.get("rollback")
                and dep.get("previous")
                and active()
            ):
                watch["paused"] = True
                failed = db.get("release", dep["release_id"])
                watch["quarantine"].append(dict(
                    source_identity(failed), release_id=failed["release_id"]
                ))
                db.put("monitor", ref, watch)
                # Recover an exact known-good artifact, even if an upstream build
                # produced a different artifact for the very same source snapshot.
                require(all(q.get("release_id") != dep["previous"] for q in watch["quarantine"]),
                        "quarantined")
                recovery = submit(
                    db, actor, "rollback", deployment=ref, release_id=dep["previous"]
                )
                incident = db.get("incident", watch["incident"])
                db.put(
                    "incident",
                    watch["incident"],
                    dict(incident, recovery_operation=recovery["operation_id"]),
                )
                drain(db, active=active)
                if (
                    db.get("operation", recovery["operation_id"])["status"]
                    == "succeeded"
                ):
                    db.put(
                        "incident",
                        watch["incident"],
                        dict(
                            incident,
                            state="resolved",
                            resolved_by=recovery["operation_id"],
                        ),
                    )
        return
    if result["status"] != "succeeded":
        return
    watch.update(failures=0, incident=None)
    db.put("monitor", ref, watch)
    policy = current["policy"]
    if "project" not in policy.get("auto_update", []) or not cfg.get("update"):
        return
    window = site.get("windows", {}).get(policy.get("window"), [])
    if datetime.now(timezone.utc).hour not in window:
        return
    update = call(db, actor, "check_updates", dict(deployment=ref))
    # A saved revision can still be previewed manually after a source change.
    # Only a successfully checked candidate can advance unattended.
    if update["update_state"] != "available":
        return
    snapshot = dict(source=update["source"], revision=update["candidate"],
                    manifest=update["candidate_manifest"], digest=update["candidate_digest"])
    if update["change"] and active() and all(source_identity(q) != snapshot for q in watch["quarantine"]):
        job = submit(db, actor, "publish", deployment=ref, revision=update["candidate"],
                     expected_snapshot=snapshot)
        drain(db, active=active)
        outcome = db.get("operation", job["operation_id"])
        # A handoff can leave the accepted job for the new manager to run.
        if outcome["status"] not in ("queued", "running", "succeeded"):
            watch["quarantine"].append(dict(snapshot, release_id=outcome.get("release_id")))
            db.put("monitor", ref, watch)


def tick(db, *, active=lambda: True):
    site = db.site()
    for ref, dep in active_deployments(db).items():
        if not active():
            return
        cfg = (
            site["environments"]
            .get(dep["environment"], {})
            .get("slots", {})
            .get(dep["name"], {})
            .get("monitor")
        )
        if cfg and dep["state"] == "running":
            try:
                observe(db, dep, cfg, active=active)
            except (Refusal, KeyError, ValueError, TypeError) as e:
                db.put(
                    "monitor_error",
                    ref,
                    dict(at=now(), code=getattr(e, "code", "invalid_monitor")),
                )
