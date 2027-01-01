"""Import a whole Compose group in place. Only the executor reads Docker.

The old release remains historical. A fingerprint proves an observed identity,
not a recipe for reproducing that identity. Do not run compose up on this data.
"""
import hashlib
import re
from copy import deepcopy

from manager import adoption
from manager.plan import deployment_ref
from manager.provenance import unit_digests
from manager.state import now
from manager.unit_handoff import _MANIFEST, _stage
from manager.units import slot_for
from providers import live_inventory, runtime
from providers.github import canonical
from sdk.contract import compact, digest, fields, label, new, require


def _static_ref(environment, slot_name, slot):
    return "slot-" + digest([environment, slot_name, slot])


def materialize(site, changes, identities=None):
    # Standalone observations have no parent transfer. Only apply an identity
    # when its original site slot is intact. A changed slot needs fresh review.
    for key, approval in (identities or {}).items():
        if not approval["handoff"].startswith("slot-"):
            continue
        environment, target = approval["environment"], approval["slot"]
        env = site.get("environments", {}).get(environment, {})
        slot = env.get("slots", {}).get(target)
        if not slot or _static_ref(environment, target, slot) != approval["handoff"]:
            continue
        unit = approval["unit"]
        require(key == deployment_ref(environment, target) and slot.get("adopt_only")
                and list(slot["units"]) == [unit], "handoff_conflict")
        obs = slot["units"][unit]["observation"]
        require(obs["identity"] == approval["original"], "handoff_conflict")
        obs["identity"] = approval["identity"]
    for handoff, transfer in changes.items():
        env = site["environments"][transfer["environment"]]
        old = env["slots"][transfer["parent_name"]]
        require(old["compose"] == transfer["compose"] and old.get("adopt_only"), "handoff_conflict")
        for dest, rows in ((site["sources"], transfer["sources"]), (env["slots"], transfer["slots"]),
                           (env.setdefault("resources", {}), transfer["resources"])):
            require(not dest.keys() & rows.keys(), "handoff_conflict")
            dest.update(deepcopy(rows))
        # A peer health check must always refer to the operator's existing local
        # configuration. Do not copy its credentials or executable into PG.
        for slot_name, slot in transfer["slots"].items():
            for name, unit in slot["units"].items():
                obs = env["slots"][slot_name]["units"][name]["observation"]
                key = deployment_ref(transfer["environment"], slot_name)
                approval = (identities or {}).get(key)
                if approval:
                    require(approval["handoff"] == handoff and approval["unit"] == name
                            and approval["original"] == obs["identity"], "handoff_conflict")
                    obs["identity"] = approval["identity"]
                if "probe_slot" in obs:
                    local = env["slots"][obs["probe_slot"]]["units"][obs["probe_unit"]]["local"]
                    obs["local"] = local
    return site


def review_container(db, key, *, apply=None):
    """Operator-only, two-pass review of one replacement. Never mutate the original transfer."""
    with db.atomic():
        site, dep, _, release, stamp = adoption._baseline(db, key, None)
        slot = slot_for(site, dep)
        prior = db.get("adoption", key)
        require(prior["scope"] == adoption.scope(site, dep, release), "release_changed")
        require(slot.get("adopt_only") and not dep.get("handed_off")
                and key == deployment_ref(dep["environment"], dep["name"])
                and dep.get("replicas", 1) == 1 and len(slot.get("units", {})) == 1,
                "invalid_adoption_target")
        name, = slot["units"]
        conf = slot["units"][name]
        require(conf.get("provider") == "docker" and "members" not in conf
                and conf.get("observation") and release["spec"]["sequence"] == [name],
                "invalid_adoption_target")
        obs = conf["observation"]
        owners = [(k, t) for k, t in db.all("compose_handoff").items()
                  if t["environment"] == dep["environment"] and dep["name"] in t["slots"]]
        extra = {}
        if owners:
            require(len(owners) == 1, "handoff_conflict")
            handoff, transfer = owners[0]
            original = transfer["slots"][dep["name"]]["units"][name]["observation"]
            require(obs["project"] == transfer["compose"], "handoff_conflict")
        else:
            original_site = db.base_site()
            registration = db.get("compose_registration", key, False)
            if registration:
                from manager.compose_registration import attach
                attach(original_site, {key: registration})
            base = slot_for(original_site, dep)
            original = base["units"][name]["observation"]
            require(base.get("adopt_only") and original["project"] == obs["project"], "handoff_conflict")
            handoff = _static_ref(dep["environment"], dep["name"], base)
            extra = dict(environment=dep["environment"], slot=dep["name"])
    details = {}
    fact = live_inventory.capture_container(obs["project"], name, peer=obs.get("peer"),
                source_files=obs.get("source_files"), local=obs.get("local"), details=details)
    require(fact["digest"] == unit_digests(release).get(name), "image_changed")
    require(fact["files"] == obs["files"], "source_changed")
    require(fact["state"] == "match" and fact["ready"] is True, "health_failed")
    facts = {name: fact}
    proposal = dict(handoff=handoff, unit=name, original=original["identity"], **extra,
                    previous_identity=obs["identity"], identity=fact["identity"])
    fingerprint = digest([stamp, proposal, facts])
    result = dict(deployment=key, release_id=dep["release_id"], compose=obs["project"],
                  unit=name, image=fact["digest"], container=details,
                  changed=obs["identity"] != fact["identity"], recorded=False, fingerprint=fingerprint)
    if apply is None:
        return result
    require(result["changed"] and apply == fingerprint, "stale_observation")
    with db.atomic():
        require(adoption._baseline(db, key, None)[-1] == stamp, "stale_observation")
        at = now()
        db.put("compose_identity", key, dict(proposal, at=at, fingerprint=fingerprint))
        current = db.site()
        require(slot_for(current, dep)["units"][name]["observation"]["identity"] == fact["identity"],
                "handoff_conflict")
        receipt = dict(at=at, scope=adoption.scope(current, dep, release), fingerprint=fingerprint,
                       units=adoption._units(release, facts), facts=digest(facts),
                       **adoption.container_proof(facts))
        db.put("adoption", key, receipt)
        db.put("adoption_history", new("review"), dict(receipt, deployment=key, container_review=proposal,
               previous=dep["release_id"], target=dep["release_id"]))
    return dict(result, recorded=True)


def _group(db, key):
    site, dep, model, release, stamp = adoption._baseline(db, key, None)
    slot = slot_for(site, dep)
    spec = release["spec"]
    require(slot.get("adopt_only") and slot.get("compose") and
            spec.get("compose", {}).get("project") == slot["compose"] and
            spec["sequence"] == slot["services"] and
            len(set(slot["services"])) == len(slot["services"]) > 1 and
            not dep.get("handed_off") and not model.get("removed") and
            model["source"] == release["source"] and release["project"] == dep["project"] and
            not any(dep.get(k) for k in ("rolling", "ingress", "bindings", "reservations",
                                         "allocations", "policy", "data", "resources")) and
            dep.get("replicas", 1) == 1 and not db.get("monitor", key, False), "handoff_in_use")
    for peer in db.all("deployment").values():
        if peer["state"] == "removed" or peer["deployment"] == key:
            continue
        require(peer["project"] != dep["project"] and not any(
            key in (b.get("provider"), b.get("ref")) for b in peer.get("bindings", {}).values()
        ), "handoff_in_use")
        other = slot_for(site, peer)
        require(not (other.get("compose") == slot["compose"] and
                     set(other.get("services", [])) & set(slot["services"])), "duplicate_owner")
        for svc, conf in other.get("units", {}).items():
            require(not (svc in slot["services"] and conf.get("observation", {}).get("project")
                         == slot["compose"]), "duplicate_owner")
    require(not any(v.get("deployment") == key for v in
                    (db.get("network", "desired", False) or {}).get("routes", {}).values()),
            "handoff_in_use")
    return site, dep, model, slot, stamp


def _bindings(cfg, refs, resources, name):
    links, deps = {}, {}
    for target in cfg.get("needs", []):
        require(target in refs and target != name and target not in links, "invalid_dependency")
        links[target] = dict(mode="shared", ref=refs[target])
        deps[target] = dict(kind="deployment", project=target, capabilities=[target])
    require("peer" not in cfg or cfg["peer"] in links, "unknown_network_owner")
    for target in cfg.get("resources", []):
        require(target in resources and target not in links, "invalid_dependency")
        links[target] = dict(mode="external", ref=target)
        deps[target] = dict(kind="resource", capabilities=resources[target]["capabilities"])
    return links, deps


def _capture(env, project, name, cfg):
    fields(cfg, "image repository", "commit needs resources source_files file_sha256 peer probe_slot probe_unit")
    obs = dict(project=project)
    for k in ("peer", "source_files", "probe_slot", "probe_unit"):
        if k in cfg:
            obs[k] = cfg[k]
    local = None
    if "probe_slot" in cfg:
        local = env["slots"][cfg["probe_slot"]]["units"][cfg["probe_unit"]]["local"]
    fact = live_inventory.capture_container(project, name, local=local, peer=cfg.get("peer"),
                                             source_files=cfg.get("source_files"))
    require(fact["digest"] == cfg["image"] and fact["files"] == cfg.get("file_sha256", []),
            "source_changed")
    obs.update(identity=fact["identity"], files=fact["files"])
    return obs, fact


def transfer(db, key, request, *, apply=None):
    fields(request, "services", "resources")
    with db.atomic():
        site, parent, model, slot, stamp = _group(db, key)
    environment = parent["environment"]
    env = site["environments"][environment]
    services = request["services"]
    require(set(services) == set(slot["services"]), "topology_changed")
    locations = {label(name): label(name + "-live") if name == parent["name"] else name
                 for name in services}
    require(len(set(locations.values())) == len(services), "handoff_conflict")
    refs = {name: deployment_ref(environment, loc) for name, loc in locations.items()}
    changes = dict(environment=environment, parent_name=parent["name"], parent=key, compose=slot["compose"],
                   sources={}, slots={}, resources={})
    for resource, capability in request.get("resources", {}).items():
        # No credentials, allocation or automatic use of externally operated data services.
        changes["resources"][label(resource)] = dict(mode="external", health="unknown",
                                                     capabilities=[label(capability)])
    require(not set(services) & {v["project"] for v in site["sources"].values()}, "handoff_conflict")
    facts, records = {}, dict(project={}, release={}, deployment={})
    base = db.path / "handoff"
    require(base.resolve() == base and base.is_absolute() and not any(
        base.is_relative_to(r["path"]) for src in site["sources"].values()
        for r in src.get("revisions", {}).values() if r.get("path")), "invalid_path")
    done = set()
    while len(done) < len(services):
        before = len(done)
        for name, cfg in sorted(services.items()):
            if name not in done and set(cfg.get("needs", ())) <= done:
                done.add(name)
        require(len(done) > before, "invalid_dependency")
    for name, cfg in sorted(services.items()):
        bindings, deps = _bindings(cfg, refs, changes["resources"], name)
        obs, fact = _capture(env, slot["compose"], name, cfg)
        facts[name] = fact
        pin = fact["digest"]
        repository = canonical(cfg["repository"])
        upstream = dict(kind="manual", repository=repository, label=repository)
        origin = dict(kind="manual", repository=repository, verified=False, sha256=pin[7:],
                      artifact=pin, label="实际运行的容器镜像")
        proof = dict(unit=name, digest=pin, repository=repository)
        if "commit" in cfg:
            require(re.fullmatch("[0-9a-f]{40}", cfg["commit"]), "invalid_github_revision")
            upstream["ref"] = origin["commit"] = proof["commit"] = cfg["commit"]
        loc, did = locations[name], refs[name]
        source = "observed-" + digest([key, name])[:20]
        version = "image-" + pin[7:19] + "-" + digest(fact["files"])[:10]
        child = dict(version=1, project=name, dependencies=deps,
                     artifacts={name: dict(kind="image", source="offline", image=pin, version=pin[7:])},
                     units={name: dict(provider="docker", artifact=name, bindings={k:k for k in deps})})
        raw = (compact(child) + "\n").encode()
        fingerprint = digest({_MANIFEST: [0, hashlib.sha256(raw).hexdigest()]})
        path = base / fingerprint
        _stage(path, raw, fingerprint)
        changes["sources"][source] = dict(project=name, current=version, manifest=_MANIFEST,
            upstream=upstream, provenance={pin:proof}, revisions={version:dict(
                path=str(path), digest=fingerprint, origin=origin)})
        changes["slots"][loc] = dict(project=name, checks={}, adopt_only=True, capabilities=[name],
                                     units={name:dict(provider="docker", observation=obs)})
        record = dict(project=name, source=source, manifest=_MANIFEST, revision=1)
        records["project"][name] = record
        candidate = runtime.resolve(changes, record, version)
        candidate["artifacts"] = {name:pin}
        rid = "rel-" + digest(candidate)[:32]
        records["release"][rid] = dict(candidate, release_id=rid)
        records["deployment"][did] = dict(project=name, name=loc, environment=environment,
            deployment=did, revision=1, version=version, release_id=rid, versions={rid:bindings},
            bindings=bindings, reservations={}, capabilities=[name], policy={}, policy_revision=0,
            state="running", health="healthy")
    materialize(site, {key:changes})
    fingerprint = digest([stamp, changes, records, facts])
    result = dict(parent=key, fingerprint=fingerprint, recorded=False, deployments=refs,
                  images={k:v["digest"] for k,v in facts.items()})
    with db.atomic():
        require(_group(db, key)[-1] == stamp, "stale_observation")
        for kind, entries in records.items():
            for ref in entries:
                require(db.get(kind, ref, False) is None, "handoff_conflict")
        if apply is None:
            return result
        require(apply == fingerprint, "stale_observation")
        at = now()
        db.put("compose_handoff", fingerprint, dict(changes, at=at, fingerprint=fingerprint))
        parent.update(handed_off=sorted(services), state="removed", health="unknown",
                      revision=parent["revision"] + 1, transferred_to=refs)
        db.put("deployment", key, parent)
        db.put("project", parent["project"], dict(model, removed=True, revision=model["revision"]+1))
        for kind, entries in records.items():
            for ref, value in entries.items():
                if kind == "deployment":
                    child = records["release"][value["release_id"]]
                    current = {value["project"]:facts[value["project"]]}
                    value["observed_at"] = at
                    db.put("adoption", ref, dict(at=at, scope=adoption.scope(site,value,child),
                           fingerprint=fingerprint, facts=digest(current), units=adoption._units(child,current),
                           **adoption.container_proof(current)))
                elif kind == "release":
                    value["created"] = at
                db.put(kind, ref, value)
    return dict(result, recorded=True)
