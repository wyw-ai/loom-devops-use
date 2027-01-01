"""Two-pass executor-host handoff from observation to a real Docker slot.

The source supplies one image. Only the original host supplies the Compose
runtime configuration. Promotion itself never starts, stops or builds a service.
"""
from copy import deepcopy
import re

from manager import adoption, intake
from manager.plan import deployment_ref
from manager.provenance import unit_digests
from manager.state import Grant, now
from manager.units import slot_for
from providers import github, managed_compose, runtime
from sdk.contract import digest, fields, label, require


def attach(site, approvals):
    for key, review in approvals.items():
        env, name, unit = review["environment"], review["name"], review["unit"]
        slot = site["environments"].get(env, {}).get("slots", {}).get(name)
        require(slot and deployment_ref(env, name) == key and digest(slot) == review["slot"],
                "handoff_conflict")
        slot["units"][unit] = dict(provider="docker", managed_compose=deepcopy(review["config"]))
        # Keep the occupied location reserved. It cannot be offered as a new launch.


def check_recipe(version, unit):
    """Only the reviewed runtime can satisfy a missing generic HTTP replica slot."""
    discovery = version.get("discovery") or {}
    require(version["kind"] == "dockerfile" and discovery.get("units") == [unit]
            and not discovery.get("inferred") and not discovery.get("dependencies"),
            "topology_change_requires_handoff")
    missing = sorted(set(discovery.get("missing", ())) - {"approved_runtime_slot"})
    require(not missing, "deployment_inputs_required", missing=missing)


def _eligible(db, site, dep, model, release, actor):
    grant = Grant(site, actor)
    grant.approved("save_project", dict(project=dep["project"]))
    require(grant.sees(dep) and grant.has("sources", model["source"]), "denied")
    slot = slot_for(site, dep)
    units = slot.get("units", {})
    require(slot.get("adopt_only") and len(units) == 1 and not dep.get("handed_off")
            and not dep.get("bindings") and not dep.get("reservations")
            and dep.get("replicas", 1) == 1 and not dep.get("rolling")
            and dep["release_id"] in dep["versions"] and not release.get("pruned")
            and release["source"] == model["source"] and release["spec"]["sequence"] == list(units),
            "invalid_adoption_target")
    unit, = units
    obs = units[unit].get("observation")
    require(units[unit]["provider"] == "docker" and obs and not obs.get("peer")
            and not obs.get("local"), "invalid_adoption_target")
    # The project default changes for future builds. Do not rebind other deployments.
    require(not any(k != dep["deployment"] and d["project"] == dep["project"]
                    and d["state"] != "removed" for k, d in db.all("deployment").items()),
            "handoff_in_use")
    prior = db.get("adoption", dep["deployment"])
    require(prior["scope"] == adoption.scope(site, dep, release)
            and len(prior["units"]) == 1 and prior["units"][0]["state"] == "match"
            and prior["units"][0]["ready"], "live_state_changed")
    runtime.root_for(site, release)
    return unit, obs, unit_digests(release)[unit], prior


def _github(db, site, dep, model, release, actor, request, unit, base):
    host = label(request["host"])
    pools = site.get("github", {})
    require(host in pools and pools[host].get("allow_dockerfile") is True
            and intake._enabled(Grant(site, actor), host), "github_dockerfile_disabled")
    repo = github.canonical(request["repository"])
    original = site["sources"][model["source"]]
    for evidence in (original.get("upstream"), release.get("origin")):
        if evidence and evidence.get("repository"):
            require(github.canonical(evidence["repository"]).casefold() == repo.casefold(),
                    "provenance_conflict")
    app = model["project"]
    sid = label("github-" + app)
    options = intake._settings(dict(branch=request.get("branch", "HEAD")))
    target = dict(project=app, repository=repo, **options)
    with intake._snapshot(db, actor, target, None, pools[host], digest(db.before_intake())) as (_, data, version):
        require(target["project"] == app and sid not in site["sources"]
                and app not in data["projects"], "project_conflict")
        entry = dict(host=host, project=app, source=sid, repository=repo, kind=version["kind"],
                     port=version["port"], managed_service=unit, previous_source=model["source"],
                     revisions={}, **options)
        if base:
            entry["base_image"] = base
        intake._pin(db, entry, version, slots=data["slots"])
        data["projects"][app] = entry
        return data, sid, version["manifest"]


def promote(db, key, request, *, apply=None):
    options = "actor url wait description"
    if "source" in request:
        fields(request, "source", options)
    else:
        fields(request, "repository host", options + " branch base_image")
    actor = label(request["actor"]) if request.get("actor", "@local") != "@local" else "@local"
    with db.atomic():
        site, dep, model, release, stamp = adoption._baseline(db, key, None)
        unit, obs, image, prior = _eligible(db, site, dep, model, release, actor)
        original = intake._catalog(db)
    base = None
    if "base_image" in request:
        tag = request["base_image"]
        require(isinstance(tag, str) and re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*:[A-Za-z0-9._-]+", tag)
                and runtime.image_id(tag) == image, "image_changed")
        base = dict(tag=tag, image=image)
    if "source" in request:
        sid = label(request["source"])
        source = site["sources"].get(sid)
        require(source and source["project"] == dep["project"] and sid != model["source"]
                and Grant(site, actor).has("sources", sid), "source_denied")
        data, path = None, source.get("manifest", model["manifest"])
    else:
        data, sid, path = _github(db, site, dep, model, release, actor, request, unit, base)
    record = dict(model, source=sid, manifest=path, revision=model["revision"] + 1)
    if "description" in request:
        require(isinstance(request["description"], str) and len(request["description"]) <= 500, "invalid_fields")
        record["description"] = request["description"]
    config = managed_compose.capture(obs, unit, image, state_dir=db.path / "compose-managed" / key,
                                     url=request.get("url"), wait=request.get("wait", 90))
    review = dict(environment=dep["environment"], name=dep["name"], unit=unit,
                  slot=digest(slot_for(site, dep)), config=config, release_id=dep["release_id"])
    # Resolve both sides against the proposed site before committing any catalog changes.
    future = db.before_intake()
    attach(future, {key: review})
    if future.get("github"):
        future = intake.materialize(future, data or original)
    source = future["sources"][sid]
    require(Grant(future, actor).has("sources", sid), "source_denied")
    candidate = runtime.resolve(future, record, source["current"])
    doc = candidate["spec"]["document"]
    require(candidate["spec"]["sequence"] == [unit] and not doc.get("dependencies")
            and doc.get("units", {}).get(unit, {}).get("provider") == "docker"
            and not doc["units"][unit].get("bindings"), "topology_change_requires_handoff")
    for item in (release, candidate):
        runtime.config_for(future["environments"][dep["environment"]], dep["name"], item)
    fingerprint = digest([stamp, review, request, record, candidate])
    result = dict(deployment=key, application=model["project"], service=unit, image=image,
                  source=sid, manifest=path, revision=candidate["revision"], rollback=dep["release_id"],
                  fingerprint=fingerprint, recorded=False)
    if apply is None:
        return result
    require(fingerprint == apply, "stale_observation")
    with db.atomic():
        require(adoption._baseline(db, key, None)[-1] == stamp and intake._catalog(db) == original
                and not db.get("compose_promotion", key, False), "stale_observation")
        db.put("compose_promotion", key, dict(review, at=now(), fingerprint=fingerprint))
        db.put("adoption_history", "managed-" + fingerprint[:24], dict(
            prior, deployment=key, previous=dep["release_id"], target=dep["release_id"], promoted_at=now()))
        db.db.execute("DELETE FROM loom_devops.documents WHERE site_id=%s AND kind='adoption' AND id=%s",
                      (db.site_id, key))
        if data is not None:
            db.put("catalog", "github", data)
        db.put("project", model["project"], record)
        db.put("deployment", key, dict(dep, health="healthy", revision=dep["revision"] + 1, observed_at=now()))
        require(slot_for(db.site(), dep) == slot_for(future, dep), "handoff_conflict")
    return dict(result, recorded=True)
