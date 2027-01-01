"""Single-writer host executor. Always write intent before changing a replica."""

from copy import deepcopy

import psycopg

from manager import routing, resources
from manager.plan import recheck
from manager.state import Grant, now
from providers import runtime as rt
from sdk.contract import Refusal, digest, new, require


def save(db, op, step, **evidence):
    if step:
        op["steps"].append(dict(at=now(), step=step, **evidence))
    roll = op.get("rollout", {})
    if roll.get("remote_build") and roll.get("request") and step != "dispatched":
        with db.atomic():
            current = db.get("operation", op["operation_id"])
            require(current.get("rollout", {}).get("request") == roll["request"], "build_reassigned")
            db.put("operation", op["operation_id"], op)
    else:
        db.put("operation", op["operation_id"], op)


def finish(db, op, status, **facts):
    if op.get("rollout", {}).get("verb") == "job" and "executor_result" not in op and op["rollout"].get("request"):
        # The manager publishes the outcome after the reverse Core receipt.
        op.update(status="running", executor_result=dict(status=status, **facts))
        save(db, op, "executor_finished")
        return
    op.update(status=status, finished=now(), **facts)
    if (status == "failed" and op["action"] == "publish"
            and op["plan_ref"].startswith("git-")):
        with db.atomic():
            save(db, op, status)
            from manager.intake import release_unused
            release_unused(db, op["deployment"])
    else:
        save(db, op, status)


def remember(db, op, dep):
    routing.record(db, op, dep)
    dep["revision"] += 1
    dep["observed_at"] = now()
    db.put("deployment", dep["deployment"], dep)
    finish(db, op, "succeeded", actual=dep.get("release_id"), health=dep["health"])


def observed_slot(site, dep):
    """A Compose handoff pins an existing container, not a runtime recipe."""
    env = site["environments"][dep["environment"]]
    slot = env.get("slots", {}).get(dep["name"], {})
    return any("observation" in unit for unit in slot.get("units", {}).values())


def _observed_health(units):
    if units and all(row["state"] == "match" and row["ready"] for row in units):
        return "healthy", None
    if any(row["state"] == "absent" or row["reason"] == "not_ready" for row in units):
        return "unhealthy", "health_failed"
    # A different identity, or no evidence, says nothing about service availability.
    if any(row["state"] == "drift" for row in units):
        return "unknown", "observation_drift"
    return "unknown", "observation_unverified"


def _verify_ingress_target(db, site, dep, release, plan):
    # Routing only changes the gateway. Pin the existing container's identity
    # and readiness before exposing it. Removal must still work during outages.
    if not observed_slot(site, dep):
        return
    if any(not r.get("deny") and r not in dep.get("ingress", []) for r in plan["ingress"]):
        from manager.adoption import probe_observed
        evidence = probe_observed(db, site, dep, release)
        health, code = _observed_health(evidence["units"])
        require(health == "healthy", code or "observation_unverified")


def _probe_observed(db, site, op, dep, release, incident):
    """Record a fresh read-only observation without invoking reconciliation."""
    from manager import adoption

    try:
        save(db, op, "probe", provider="observation")
        evidence = adoption.probe_observed(db, site, dep, release)
        health, code = _observed_health(evidence["units"])
        with db.atomic():
            adoption.record_observed(db, site, dep, release, evidence)
            dep.update(health=health, observed_at=evidence["at"], revision=dep["revision"] + 1)
            db.put("deployment", dep["deployment"], dep)
            alert = db.get("incident", incident) if incident else None
            if alert:
                require(alert["deployment"] == dep["deployment"], "not_found")
            result = dict(health=health, actual=dep["release_id"])
            if health == "healthy":
                if alert and alert["state"] == "open":
                    db.put("incident", incident, dict(alert, state="resolved", resolved_by=op["operation_id"]))
                return finish(db, op, "succeeded", **result)
            if health == "unhealthy":
                if not alert or alert["state"] != "open":
                    incident = new("incident")
                    db.put("incident", incident, dict(
                        incident=incident, project=op["project"], environment=op["environment"],
                        deployment=dep["deployment"], operation_id=op["operation_id"],
                        state="open", code=code, at=evidence["at"]))
                result["incident"] = incident
            return finish(db, op, "failed", code=code, **result)
    except psycopg.Error:
        raise
    except Exception as exc:
        # No mutation was attempted on the host. A stale observation or provider
        # failure is a definite probe failure, even on a remote executor.
        return finish(db, op, "failed", code=getattr(exc, "code", "observation_unverified"),
                      health="unknown")


def run(db, op):
    site = db.site()
    key = op["operation_id"]
    a = op["action"]
    plan = db.get("plan", op["plan_ref"])
    grant = Grant(site, op["actor"])
    bound = plan["bound"]
    inputs = plan["args"]
    deployed = bound.get("deployed", {})
    ref = op.get("deployment")
    old = db.get("deployment", ref, False) if ref else None
    if old and old["state"] == "removed":
        old = None
    if op["status"] == "running":
        if (op.get("touched") or op.get("preparing_resources")) and a in ("publish", "deploy", "rollback"):
            require(plan["site_hash"] == digest(site), "outcome_unknown")
            return recover(db, site, op, old, deployed, "interrupted")
        if a == "set_ingress" and op.get("network_tx"):
            require(plan["site_hash"] == digest(site), "outcome_unknown")
            routing.restore(db, site, op)
            return finish(db, op, "failed", code="interrupted", recovery="restored")
        if a not in ("healthcheck", "build"):
            raise Refusal("outcome_unknown")
    package = bound.get("package")
    if package and op["status"] == "running":
        require(plan["site_hash"] == digest(site), "authority_changed")
        grant.approved("build", plan)
        if op.get("poll_after", 0) > now():
            return
    elif a != "healthcheck":
        recheck(db, site, grant, plan)
        from manager.adoption import GUARDED, reobserve
        if old and a in GUARDED:
            reobserve(db, site, old)
        if a == "save_project" and inputs.get("mode") == "update":
            for dep in db.all("deployment").values():
                if dep.get("state") != "removed" and dep["project"] == op["project"]:
                    reobserve(db, site, dep)
    else:
        grant.check(a, op)
        require(old and old["revision"] == deployed["revision"], "stale_plan")
    if not package or op["status"] != "running":
        op["status"] = "running"
        save(db, op, "started")
    if a in ("remove_project", "save_project"):
        project = op["project"]
        if a == "remove_project":
            entry = dict(db.get("project", project), removed=True)
        else:
            entry = bound["record"]
        with db.atomic():
            db.put("project", project, entry)
            finish(db, op, "succeeded", revision=entry["revision"])
        return
    if a in ("build", "publish"):
        candidate = deepcopy(bound["candidate"])
        if package:
            from executor.packages import tick
            if not tick(db, site, op, package, candidate):
                return
        else:
            save(db, op, "build", digest=candidate["digest"])
            candidate["artifacts"] = rt.build(site, candidate)
        rid = "rel-" + digest(candidate)[:32]
        op["release_id"] = rid
        with db.atomic():
            # Rebuilding the exact same release must not rewrite its birth time.
            existing = db.get("release", rid, False)
            if existing:
                expected = dict(candidate, release_id=rid, created=existing["created"])
                require(dict(existing, pruned=False) == dict(expected, pruned=False),
                        "release_conflict")
                if existing.get("pruned"):
                    db.put("release", rid, expected)
            else:
                db.put("release", rid, dict(candidate, release_id=rid, created=now()))
            save(db, op, "verified", release_id=rid)
            if a == "build":
                return finish(db, op, "succeeded")
            if site["sources"][candidate["source"]].get("approve_digest"):
                return finish(
                    db, op, "succeeded", deployed=False, next="await_digest_approval"
                )
    if a in ("publish", "deploy", "rollback"):
        rid = op["release_id"]
        candidate = db.get("release", rid)
        rt.root_for(site, candidate)
        spec = candidate["spec"]
        slot = rt.config_for(
            site["environments"][op["environment"]], deployed["name"], candidate
        )
        slot = resources.runtime_slot(db, slot, deployed, candidate)
        policy = spec["document"].get("maintenance", {})
        rt.verify(slot, policy.get("before_update", []))
        if old and "compose" in spec:
            baseline = db.get("release", old["release_id"])
            require("compose" in baseline["spec"], "topology_changed")
        op["touched"] = []
        try:
            if not old and any("allocation" in b for b in deployed["bindings"].values()):
                require(digest(db.site()) == plan["site_hash"], "authority_changed")
                op["preparing_resources"] = True
                save(db, op, "preparing_resources")
                resources.provision(db, site, deployed, key)
            if not old:
                manage_bound(db, slot, op, deployed, candidate, "prepare")
            for name in spec["sequence"]:
                require(digest(db.site()) == plan["site_hash"], "authority_changed")
                op["touched"].append(name)
                save(db, op, "switching", unit=name)
                rt.action(
                    site, slot, deployed, candidate, name, "apply", key + ":" + name
                )
                save(db, op, "healthy", unit=name)
            rt.verify(
                slot, policy.get("verify", []) + deployed["policy"].get("checks", [])
            )
            deployed.update(state="running")
            routing.apply(db, site, op, bound, deployed, candidate)
        except psycopg.Error:
            # A checkpoint may have committed. Reconcile it on a fresh session
            # before performing any more host actions, including recovery.
            raise
        except Exception as exc:
            code = getattr(exc, "code", "provider_failed")
            if code == "outcome_unknown":
                raise
            routing.restore(db, site, op)
            # A single in-place service cannot leave the old image serving on
            # another replica while an operator investigates a failed switch.
            in_place = (old and deployed.get("state_mounts")) or any(
                "managed_compose" in u for u in slot.get("units", {}).values())
            default = "rollback" if in_place else "pause"
            if deployed["policy"].get("on_failure", policy.get("on_failure", default)) == "rollback":
                return recover(db, site, op, old, deployed, code)
            finish(db, op, "waiting", code=code, recovery="paused")
            return
        if old and old["release_id"] != rid:
            deployed["previous"] = old["release_id"]
        deployed.update(
            release_id=rid,
            state="running",
            health="healthy",
            version=candidate["revision"],
        )
        deployed["versions"][rid] = deployed["bindings"]
        with db.atomic():
            from manager import edge_control
            edge_control.commit_entry(db, op, bound)
            remember(db, op, deployed)
        return
    release = db.get("release", old["release_id"])
    if a == "healthcheck" and observed_slot(site, old):
        return _probe_observed(db, site, op, old, release, inputs.get("incident"))
    slot = rt.config_for(site["environments"][op["environment"]], old["name"], release)
    slot = resources.runtime_slot(db, slot, old, release)
    if a == "set_ingress":
        try:
            _verify_ingress_target(db, site, old, release, bound["network"])
            routing.apply(db, site, op, bound, old, release)
        except psycopg.Error:
            raise
        except Exception:
            routing.restore(db, site, op)
            raise
    elif a == "set_policy":
        old["policy"].update(inputs["changes"])
        old["policy_revision"] += 1
    elif a in ("healthcheck", "change_runtime", "undeploy"):
        intent = inputs.get("intent", "probe" if a == "healthcheck" else "undeploy")
        original = deepcopy(old)
        before = intent in ("stop", "undeploy") or (
            intent == "scale"
            and inputs["replicas"] < old.get("replicas", slot.get("max_replicas", 0))
        )
        if intent == "scale":
            old["replicas"] = inputs["replicas"]
            if "rolling" in plan["effect"]:
                old["rolling"] = plan["effect"]["rolling"]
        try:
            old["state"] = {"stop": "stopped", "undeploy": "removed"}.get(
                intent, "running"
            )
            if before:
                routing.apply(db, site, op, bound, old, release)
                if op.get("network_tx"):
                    op["network_tx"]["detached"] = True
            steps = release["spec"]["sequence"]
            for unit in reversed(steps) if intent in ("stop", "undeploy") else steps:
                save(db, op, intent, unit=unit)
                rt.action(site, slot, old, release, unit, intent, key + ":" + unit)
            if intent == "undeploy":
                manage_bound(db, slot, op, old, release, "release")
                resources.provision(db, site, old, key, release=True)
            if intent not in ("stop", "undeploy"):
                rt.verify(
                    slot,
                    release["spec"]["document"].get("maintenance", {}).get("verify", [])
                    + old["policy"].get("checks", []),
                )
            if intent == "probe" and old.get("ingress"):
                routing.observe(site, old)
            elif not before:
                routing.apply(db, site, op, bound, old, release)
        except Refusal as e:
            detached = op.get("network_tx", {}).get("detached")
            if not detached:
                routing.restore(db, site, op)
            old = original
            if detached:
                # Some members may already have stopped. Never point traffic
                # back to them until the operator has reconciled the operation.
                old.update(
                    ingress_status="unknown", public_checks=[], ingress_error=e.code
                )
                old.pop("ingress_retry_at", None)
                op["recovery"] = "kept_drained"
            old.update(health="unhealthy", observed_at=now())
            incident = inputs.get("incident") or new("incident")
            with db.atomic():
                db.put(
                    "incident",
                    incident,
                    dict(
                        incident=incident,
                        project=op["project"],
                        environment=op["environment"],
                        deployment=ref,
                        operation_id=key,
                        state="open",
                        code=e.code,
                        at=now(),
                    ),
                )
                db.put("deployment", ref, old)
                finish(
                    db,
                    op,
                    "failed" if a == "healthcheck" else "unknown",
                    incident=incident,
                    code=e.code,
                )
            return
        old["state"] = {"stop": "stopped", "undeploy": "removed"}.get(intent, "running")
        old["health"] = "healthy" if old["state"] == "running" else "inactive"
        if inputs.get("incident"):
            alert = db.get("incident", inputs["incident"])
            db.put(
                "incident",
                inputs["incident"],
                dict(alert, state="resolved", resolved_by=key),
            )
    elif a in ("backup", "restore"):
        store = db.path / "backups"
        store.mkdir(mode=0o700, exist_ok=True)
        if a == "backup" or inputs.get("destination") == "replace":
            bid = new("backup")
            record = rt.backup(site, slot, old, inputs["data"], store, bid)
            db.put(
                "backup",
                bid,
                dict(
                    record,
                    project=old["project"],
                    environment=old["environment"],
                    created=now(),
                ),
            )
            op["backup_id"] = bid
            save(db, op, "backup_verified", backup_id=bid)
        if a == "restore":
            rt.restore(
                slot,
                db.get("backup", inputs["backup_id"]),
                inputs["destination"],
                store,
                key,
            )
            op["restored_to"] = inputs["destination"]
    elif a == "prune":
        for rid in plan["effect"]["candidates"]:
            release = db.get("release", rid)
            keep = {
                i
                for k, r in db.all("release").items()
                if k != rid and not r.get("pruned")
                for i in r["artifacts"].values()
            }
            for name, img in release["artifacts"].items():
                if img in keep or not img.startswith("sha256:"):
                    continue
                # Remove only our own build tag. Never delete by image ID or touch volumes.
                tag = "loom-managed:" + digest([release["digest"], name])[:32]
                if rt.docker("images", "-q", tag) and rt.image_id(tag) == img:
                    rt.docker("image", "rm", tag)
            db.put("release", rid, dict(release, pruned=True))
            save(db, op, "pruned", release_id=rid)
    else:
        raise Refusal("invalid_action")
    with db.atomic():
        remember(db, op, old)
        if a == "undeploy" and site.get("github"):
            from manager.intake import release_unused
            release_unused(db, ref)


def manage_bound(db, slot, op, dep, candidate, verb):
    for k, item in dep["bindings"].items():
        if item["mode"] == "dedicated":
            save(db, op, verb + "_dependency", dependency=k)
            rt.adapter(
                slot["sandbox"],
                verb,
                dict(
                    operation=op["operation_id"] + ":" + verb + ":" + k,
                    deployment=dep["deployment"],
                    dependency=k,
                    retain=True,
                    template=candidate["spec"]["templates"][k],
                    artifacts=candidate["artifacts"],
                ),
            )


def recover(db, site, op, old, dep, code):
    desired = db.get("release", op["release_id"])
    prior = db.get("release", old["release_id"]) if old else desired
    slot = rt.config_for(site["environments"][dep["environment"]], dep["name"], prior)
    slot = resources.runtime_slot(db, slot, old or dep, prior)
    save(db, op, "recovering", code=code)
    routing.restore(db, site, op)
    try:
        for unit in reversed(op["touched"]):
            rt.action(
                site,
                slot,
                old or dep,
                prior,
                unit,
                "apply" if old else "undeploy",
                op["operation_id"] + ":recovery:" + unit,
            )
            save(db, op, "recovered", unit=unit)
        if not old:
            manage_bound(db, slot, op, dep, prior, "release")
            resources.provision(db, site, dep, op["operation_id"], release=True)
        else:
            for unit in prior["spec"]["sequence"]:
                rt.action(
                    site,
                    slot,
                    old,
                    prior,
                    unit,
                    "stop" if old["state"] == "stopped" else "probe",
                    op["operation_id"] + ":verify:" + unit,
                )
            if old["state"] != "stopped":
                rt.verify(
                    slot,
                    prior["spec"]["document"].get("maintenance", {}).get("verify", [])
                    + old["policy"].get("checks", []),
                )
    except psycopg.Error:
        raise
    except Exception:
        finish(db, op, "unknown", code=code, recovery="verification_failed")
        return
    finish(
        db,
        op,
        "failed",
        code=code,
        recovery="restored" if old else "removed",
        actual=old and old["release_id"],
    )


def drain(db, *, active=lambda: True):
    with db.leader():
        for op in reversed(db.pending().values()):
            if op["status"] not in ("queued", "running"):
                continue
            # An earlier job may have switched the active manager mid-batch.
            if not active():
                return
            try:
                run(db, op)
            except psycopg.Error:
                raise
            except Exception as e:
                reason = getattr(e, "code", "executor_error")
                state = (
                    "unknown"
                    if reason == "outcome_unknown"
                    or (
                        op["status"] == "running"
                        and op["action"] not in ("build", "healthcheck")
                        and reason == "executor_error"
                    )
                    else "failed"
                )
                finish(db, op, state, code=reason)
