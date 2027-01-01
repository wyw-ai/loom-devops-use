"""Existing deployment handoff. Only the executor host may collect observations.

The Manager reads redacted receipts, never Docker or OIC. Recording a mismatch
does not change the running release, any bindings, or the ownership of a unit.
"""
import argparse
import json
from contextlib import closing
from pathlib import Path

from manager import source_binding
from manager.provenance import unit_digests
from manager.state import Store, now
from manager.units import slot_for
from providers import live_inventory, runtime
from sdk.contract import Refusal, digest, label, new, require

MAX_AGE_MS = 15 * 60 * 1000
GUARDED = {"publish", "deploy", "rollback", "change_runtime", "undeploy", "restore"}


def scope(site, dep, release):
    # Ignore catalog growth. A changed binding, release, location, topology or
    # runtime input invalidates every outstanding observation.
    return digest([slot_for(site, dep), release, {k: dep.get(k) for k in
                   ("deployment", "environment", "project", "name", "release_id",
                    "replicas", "bindings", "reservations", "state")}])


def container_proof(facts):
    """A service link may name a single observed instance, never an entire group."""
    if len(facts) == 1:
        fact = next(iter(facts.values()))
        if fact.get("state") == "match" and fact.get("ready") and fact.get("container"):
            return {"container": fact["container"]}
    return {}


def _units(release, facts):
    names = release["spec"]["sequence"]
    pins = unit_digests(release)
    require(names and len(set(names)) == len(names) and set(names) == set(facts),
            "topology_changed")
    result = []
    for name in names:
        item = facts[name]
        status = item.get("state", "unknown")
        require(status in ("match", "absent", "drift", "unknown"), "invalid_observation")
        if status == "match":
            require(pins.get(name) and item.get("digest") == pins[name]
                    and item.get("ready") is True, "invalid_observation")
        result.append(dict(name=name, state=status, expected=pins.get(name),
                           digest=item.get("digest"), ready=item.get("ready") is True,
                           reason=item.get("reason", "unknown"),
                           rollback_verified=item.get("rollback_verified") is True))
    return result


def probe_only(db, site, dep):
    slot = site["environments"].get(dep.get("environment"), {}).get("slots", {}).get(dep.get("name"), {})
    if not dep.get("release_id") or not any(u.get("provider") == "native" and
            (slot.get("adopt_only") or u.get("probe_only")) for u in slot.get("units", {}).values()):
        return False
    return runtime.probe_only(slot, db.get("release", dep["release_id"]))


def describe(db, site, grant, dep, *, summary=False):
    if probe_only(db, site, dep):
        return dict(state="probe_only", blockers=["probe_only"],
                    hint="当前适配器只能检查健康。请先接入可执行的部署配方并验证回退，再发布、重启或回滚。")
    record = db.get("adoption", dep["deployment"], False)
    if not record:
        slot = site["environments"].get(dep.get("environment"), {}).get("slots", {}).get(dep.get("name"), {})
        if any("observation" in u for u in slot.get("units", {}).values()):
            return dict(state="unknown", blockers=["observed_container", "observation_missing"],
                        hint="已有容器尚未完成身份核对，请先从执行宿主采集运行证据。")
        return None
    release = db.get("release", dep["release_id"])
    model = db.get("project", dep["project"])
    binding = source_binding.suggest(site, model, release, grant=grant)
    blockers = []
    observed = any("observation" in unit for unit in slot_for(site, dep).get("units", {}).values())
    if observed:
        blockers.append("observed_container")
    age = now() - record["at"]
    if record["scope"] != scope(site, dep, release):
        blockers.append("release_changed")
    if not 0 <= age <= MAX_AGE_MS:
        blockers.append("observation_stale")
    rows = record["units"]
    states = {r["state"] for r in rows}
    if "drift" in states or "absent" in states:
        blockers.append("unit_drift")
    if "unknown" in states:
        blockers.append("unit_unknown")
    if any(not r["ready"] for r in rows):
        blockers.append("unit_unavailable")
    if any(not r["rollback_verified"] for r in rows):
        blockers.append("rollback_unverified")
    if binding["state"] != "bound":
        blockers.append("source_conflict" if binding["state"] == "conflict" else "source_unbound")
    if dep.get("handed_off"):
        blockers.insert(0, "group_frozen")
        state, hint = "partial", "部分单元已独立接管。原组合只保留历史与差异，禁止整组操作。"
        rows = [r for r in rows if r["name"] not in dep["handed_off"]]
    elif "release_changed" in blockers or "observation_stale" in blockers:
        state, hint = "unknown", "登记或核对时效已变。请在执行宿主重新核对，勿沿用旧结果。"
    elif "unit_drift" in blockers:
        state, hint = "drift", "实测与登记不同。请核对差异单元和数据挂载，禁止整组覆盖。"
        if observed and any(row.get("reason") == "identity_changed" for row in rows):
            hint = "容器身份已变化。请在执行宿主核对镜像、配置、挂载及网络后重新确认实例，健康检查不会自动接管。"
    elif "unit_unknown" in blockers:
        state = "partial" if "match" in states else "unknown"
        hint = "缺少执行宿主的有效回执，请核对实例、通道和归属。"
    else:
        state = "verified"
        hint = ("尚未验证当前制品可用于回退，请先核准回退包。" if "rollback_unverified" in blockers
                else binding["hint"] if blockers else "实测符合登记。发布前还会重新核对运行实例。")
        if observed:
            hint = "已核对原容器和依赖。单实例未登记可无中断接替的副本和恢复方案，禁止直接替换或重启。"
    result = dict(state=state, observed_at=record["at"] // 1000, blockers=blockers,
                  unit_count=len(rows), hint=hint, source_binding=binding)
    if observed and state == "drift" and any(
            row["state"] == "absent" or row.get("reason") == "not_ready" for row in rows):
        result.update(observed_health="unhealthy", hint="未找到登记的容器或服务未就绪。请核对运行状态后重新检查健康。")
    if summary:
        # A receipt renewal without a state change must not invalidate discovery cursors.
        result.pop("observed_at")
    if not summary and all(grant.has("sources", k) for k in (model["source"], release["source"])):
        result["units"] = rows
    return result


def protect(db, site, grant, dep, action, lock):
    if action not in GUARDED:
        return
    view = describe(db, site, grant, dep, summary=True)
    if view is None:
        return
    # An existing recovery release does not need a network feed. It does need
    # a known baseline and a safe way to undo the proposed change.
    blocked = [b for b in view["blockers"] if action in ("publish", "deploy")
               or not b.startswith("source_")]
    require(not blocked, "adoption_blocked", blockers=blocked, hint=view["hint"])
    lock["observation"] = db.get("adoption", dep["deployment"])["fingerprint"]


def reobserve(db, site, dep):
    record = db.get("adoption", dep["deployment"], False)
    if not record:
        return
    release = db.get("release", dep["release_id"])
    facts = live_inventory.observe(site, dep, release)["units"]
    require(record["scope"] == scope(site, dep, release) and
            record["facts"] == digest(facts) and 0 <= now() - record["at"] <= MAX_AGE_MS,
            "live_state_changed")


def _baseline(db, key, release_id):
    require(not db.pending(), "busy")
    site = db.site()
    dep = db.get("deployment", key)
    require(dep["deployment"] == key and dep["state"] == "running"
            and key != site.get("self_deployment_ref"), "invalid_adoption_target")
    current = db.get("release", dep["release_id"])
    model = db.get("project", dep["project"])
    target = current
    if release_id and release_id != dep["release_id"]:
        require(not dep.get("handed_off"), "group_frozen")
        # Re-associate only a previously used release with exactly the same
        # data bindings. Never fabricate a release from a container tag.
        require(release_id in dep["versions"] and dep["versions"][release_id] == dep["bindings"],
                "binding_change_requires_handoff")
        target = db.get("release", release_id)
        require(target["release_id"] == release_id and not target.get("pruned")
                and target["source"] == current["source"]
                and target["manifest"] == current["manifest"]
                and target["spec"]["sequence"] == current["spec"]["sequence"]
                and target["spec"]["document"].get("dependencies") ==
                current["spec"]["document"].get("dependencies"), "topology_changed")
    require(model["project"] == target["project"] == dep["project"]
            and not model.get("removed"), "bad_release")
    prior = db.get("adoption", key, False)
    return site, dep, model, target, digest([str(db.site_id), site, dep, model, current, target, prior])


def capture(db, key, *, release_id=None, apply=None):
    """Dry run by default. Reobserve at commit, compare-and-set under the writer lock."""
    with db.atomic():
        site, dep, model, target, stamp = _baseline(db, key, release_id)
    changed = target["release_id"] != dep["release_id"]
    if changed:
        runtime.root_for(site, target)
        runtime.config_for(site["environments"][dep["environment"]], dep["name"], target)
    facts = live_inventory.observe(site, dep, target)["units"]
    rows = _units(target, facts)
    if changed:
        require(all(r["state"] == "match" and r["rollback_verified"] for r in rows),
                "release_not_proven")
    fingerprint = digest([stamp, facts])
    result = dict(deployment=key, current=dep["release_id"], target=target["release_id"],
                  fingerprint=fingerprint, units=rows, recorded=False,
                  source_binding=source_binding.suggest(site, model, target))
    if apply is None:
        return result
    require(fingerprint == apply, "stale_observation")
    with db.atomic():
        require(_baseline(db, key, release_id)[-1] == stamp, "stale_observation")
        if changed:
            dep.update(previous=dep["release_id"], release_id=target["release_id"],
                       version=target["revision"], revision=dep["revision"] + 1)
            db.put("deployment", key, dep)
        receipt = dict(at=now(), scope=scope(site, dep, target), facts=digest(facts),
                       fingerprint=fingerprint, units=rows, **container_proof(facts))
        db.put("adoption", key, receipt)
        db.put("adoption_history", new("review"), dict(receipt, deployment=key,
               previous=result["current"], target=result["target"]))
    return dict(result, recorded=True)


def materialize(site, records):
    """One PG transaction owns the transfer. No rewrite of the static site file.

    Resolve existing OIC bindings from their original config. The journal holds
    no additional copy of credentials and cannot silently change owner.
    """
    for record in records.values():
        env = site["environments"][record["environment"]]
        old = env["slots"][record["parent_name"]]
        for unit, target in record["units"].items():
            app, source = target["app"], target["source"]
            require(app not in env["slots"] and source not in site["sources"], "handoff_conflict")
            conf = old["units"][unit]
            env["slots"][app] = dict(project=app, checks={}, adopt_only=True, units={unit: conf})
            site["sources"][source] = target["config"]
    return site


def _collect(site, dep, release):
    facts = live_inventory.observe(site, dep, release)["units"]
    return dict(facts=facts, units=_units(release, facts), at=now())


def _record(db, dep, prior, stamp, evidence):
    key = dep["deployment"]
    facts = evidence["facts"]
    changed = prior["facts"] != digest(facts)
    # Retain the last proven association on drift. A renamed/replaced instance
    # must not come back as an apparently healthy external link.
    receipt = dict(prior, units=evidence["units"], facts=digest(facts), at=evidence["at"],
                   **container_proof(facts))
    if changed:
        receipt["fingerprint"] = digest([stamp, facts])
        db.put("adoption_history", new("review"), dict(receipt, deployment=key,
               previous=dep["release_id"], target=dep["release_id"]))
    db.put("adoption", key, receipt)
    return changed


def _probe_stamp(db, site, dep, release):
    key = dep["deployment"]
    prior = db.get("adoption", key)
    require(dep["state"] == "running" and not dep.get("handed_off")
            and dep["release_id"] == release["release_id"]
            and prior["scope"] == scope(site, dep, release), "release_changed")
    return digest([dep, prior]), prior


def probe_observed(db, site, dep, release):
    """A queued probe already owns the job, so it cannot use the idle-host CLI."""
    slot = slot_for(site, dep)
    units = slot.get("units", {})
    require(slot.get("adopt_only") and units and set(units) == set(release["spec"]["sequence"])
            and all(u.get("provider") == "docker" and u.get("observation") for u in units.values()),
            "invalid_adoption_target")
    stamp, _ = _probe_stamp(db, site, dep, release)
    return dict(_collect(site, dep, release), stamp=stamp)


def record_observed(db, site, dep, release, evidence):
    """Commit the same evidence as the health result under the caller's writer lock."""
    require(db.in_transaction, "transaction_required")
    current = db.get("deployment", dep["deployment"])
    target = db.get("release", current["release_id"])
    stamp, prior = _probe_stamp(db, db.site(), current, target)
    require(current == dep and target == release and evidence["stamp"] == stamp
            and scope(site, dep, release) == prior["scope"], "stale_observation")
    _record(db, dep, prior, stamp, evidence)


def refresh(db, key, *, expected=None):
    """Refresh facts for a previously reviewed identity. Do not adopt a new one."""
    with db.atomic():
        site, dep, model, target, stamp = _baseline(db, key, None)
        prior = db.get("adoption", key)
        if expected is not None:
            require(expected == stamp, "stale_observation")
        require(prior["scope"] == scope(site, dep, target), "release_changed")
    evidence = _collect(site, dep, target)
    with db.atomic():
        require(_baseline(db, key, None)[-1] == stamp, "stale_observation")
        changed = _record(db, dep, prior, stamp, evidence)
    return dict(deployment=key, changed=changed, units=evidence["units"])


def renew_one(db, node):
    """One enrolled deployment per idle tick on the first healthy eligible executor."""
    from manager import fabric
    due = now() - MAX_AGE_MS // 2
    rows = db.all("adoption")
    for key, row in sorted(rows.items(), key=lambda pair: pair[1]["at"]):
        if row["at"] > due or db.pending():
            return
        try:
            site, dep, _, target, stamp = _baseline(db, key, None)
            if dep.get("handed_off") or row["scope"] != scope(site, dep, target):
                continue
            pool = fabric.executor_pool(site["environments"][dep["environment"]])
            if node not in pool:
                continue
            live = fabric.live_executors(db, pool)
            if next((n for n in pool if n in live), None) == node:
                return refresh(db, key, expected=stamp)
        except Refusal:
            continue


def separate(db, key, units, *, apply=None):
    """Split verified independent OIC packages without invoking any runtime write."""
    from manager.unit_handoff import split
    with db.atomic():
        site, dep, model, release, stamp = _baseline(db, key, None)
        require(not set(units).intersection(dep.get("handed_off", [])), "duplicate_owner")
        require(not any(any(b.get("ref") == key or b.get("provider") == key
                            for b in d.get("bindings", {}).values())
                        for d in db.all("deployment").values() if d.get("state") != "removed"),
                "handoff_in_use")
        require(not any(r.get("deployment") == key for r in
                        (db.get("network", "desired", False) or {}).get("routes", {}).values()),
                "handoff_in_use")
    runtime.root_for(site, release)
    facts = live_inventory.observe(site, dep, release)["units"]
    additions, records = split(site, dep, release, facts, units, db.path / "handoff")
    review = dict(environment=dep["environment"], parent_name=dep["name"], units={})
    for name, slot in additions["slots"].items():
        unit, = slot["units"]
        src = records["project"][name]["source"]
        config = additions["sources"][src]
        review["units"][unit] = dict(app=name, source=src, config=config)
    fingerprint = digest([stamp, facts, review, records])
    result = dict(fingerprint=fingerprint, recorded=False, applications=sorted(records["project"]),
                  parent=key, remaining=sorted(set(facts) - set(units) - set(dep.get("handed_off", []))))
    with db.atomic():
        require(_baseline(db, key, None)[-1] == stamp, "stale_observation")
        for kind, entries in records.items():
            for ref in entries:
                require(db.get(kind, ref, False) is None, "handoff_conflict")
        if apply is None:
            return result
        require(apply == fingerprint, "stale_observation")
        review.update(at=now(), parent=key, fingerprint=fingerprint)
        db.put("unit_handoff", fingerprint, review)
        child_site = materialize(site, {key: review})
        dep["handed_off"] = sorted(set(dep.get("handed_off", [])) | set(units))
        dep["revision"] += 1
        db.put("deployment", key, dep)
        db.put("adoption", key, dict(at=now(), scope=scope(child_site, dep, release),
               fingerprint=fingerprint, facts=digest(facts), units=_units(release, facts)))
        for kind, entries in records.items():
            for ref, value in entries.items():
                if kind == "deployment":
                    child = records["release"][value["release_id"]]
                    unit, = child["spec"]["sequence"]
                    current = {unit: facts[unit]}
                    value["observed_at"] = review["at"]
                    db.put("adoption", ref, dict(at=review["at"], scope=scope(child_site, value, child),
                           fingerprint=fingerprint, facts=digest(current), units=_units(child, current)))
                db.put(kind, ref, value)
    return dict(result, recorded=True)


def main():
    p = argparse.ArgumentParser(description="Verify an existing deployment on its executor host")
    p.add_argument("--site", required=True, type=Path)
    p.add_argument("--deployment")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--release-id", help="Reconcile only a matching, previously used release")
    mode.add_argument("--separate", nargs="+", metavar="UNIT", help="Split independent local OIC packages")
    mode.add_argument("--compose-group", type=Path, help="Observe an existing Compose group from a reviewed JSON map")
    mode.add_argument("--observe-compose", type=Path,
                      help="Register one existing Compose service from a reviewed JSON map")
    mode.add_argument("--manage-compose", type=Path,
                      help="Promote a verified Compose service using a reviewed source binding")
    mode.add_argument("--review-container", action="store_true",
                      help="Review a replacement Compose container for an unchanged release")
    mode.add_argument("--refresh", action="store_true", help="Recheck an enrolled deployment")
    p.add_argument("--apply", metavar="REVIEWED_FINGERPRINT")
    args = p.parse_args()
    if bool(args.observe_compose) == bool(args.deployment):
        p.error("supply --deployment except when registering a service with --observe-compose")
    try:
        require((args.site / "site.id").is_file(), "site_not_registered")
        with closing(Store(args.site)) as db:
            if args.observe_compose:
                from manager.compose_registration import observe
                from sdk.contract import loads
                result = observe(db, loads(args.observe_compose.read_bytes()), apply=args.apply)
            elif args.manage_compose:
                from manager.compose_promotion import promote
                from sdk.contract import loads
                result = promote(db, label(args.deployment), loads(args.manage_compose.read_bytes()), apply=args.apply)
            elif args.compose_group:
                from manager.compose_handoff import transfer
                from sdk.contract import loads
                result = transfer(db, label(args.deployment), loads(args.compose_group.read_bytes()), apply=args.apply)
            elif args.review_container:
                from manager.compose_handoff import review_container
                result = review_container(db, label(args.deployment), apply=args.apply)
            elif args.refresh:
                require(not args.apply, "invalid_fields")
                result = refresh(db, label(args.deployment))
            elif args.separate:
                result = separate(db, label(args.deployment), args.separate, apply=args.apply)
            else:
                result = capture(db, label(args.deployment), release_id=args.release_id, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False))
    except Refusal as exc:
        raise SystemExit(exc.code) from None


if __name__ == "__main__":
    main()
