"""Register one existing Compose service for observation on its executor host."""
from copy import deepcopy
import hashlib
import re

from manager import adoption
from manager.plan import deployment_ref
from manager.state import now
from manager.unit_handoff import _MANIFEST, _stage
from providers import live_inventory, runtime
from providers.github import canonical
from sdk.contract import compact, digest, fields, label, require


def _unowned(site, project, service):
    for env in site["environments"].values():
        for slot in env.get("slots", {}).values():
            require(not (slot.get("compose") == project and service in slot.get("services", ())),
                    "duplicate_owner")
            for name, unit in slot.get("units", {}).items():
                for kind in ("observation", "managed_compose"):
                    conf = unit.get(kind, {})
                    require(not (conf.get("project") == project and conf.get("service", name) == service),
                            "duplicate_owner")


def attach(site, rows):
    for key, row in rows.items():
        env, name, source = row["environment"], row["name"], row["source"]
        require(key == deployment_ref(env, name) and env in site["environments"], "handoff_conflict")
        slots = site["environments"][env].setdefault("slots", {})
        sources = site.setdefault("sources", {})
        require(name not in slots and source not in sources, "handoff_conflict")
        _unowned(site, row["compose"], row["service"])
        slots[name] = deepcopy(row["slot"])
        sources[source] = deepcopy(row["config"])
    return site


def _baseline(db, env, app, compose, service, key, source):
    require(not db.pending(), "busy")
    site = db.site()
    target = site["environments"].get(env)
    require(target is not None and not target.get("offline") and not target.get("taken_over"),
            "environment_offline")
    _unowned(site, compose, service)
    sources = site.get("sources", {})
    require(app not in target.get("slots", {}) and source not in sources
            and not any(s["project"] == app for s in sources.values())
            and not db.get("project", app, False) and not any(
                db.get(kind, key, False) for kind in ("deployment", "adoption", "compose_identity",
                                                       "compose_registration", "compose_promotion"))
            and not any(d["project"] == app or (d["environment"], d["name"]) == (env, app)
                        for d in db.all("deployment").values()), "handoff_conflict")
    return site, digest([str(db.site_id), site])


def observe(db, request, *, apply=None):
    fields(request, "environment application compose service repository image", "commit")
    env, app, compose, unit = (label(request[k]) for k in ("environment", "application", "compose", "service"))
    image, repo = request["image"], canonical(request["repository"])
    require(isinstance(image, str) and re.fullmatch("sha256:[0-9a-f]{64}", image), "unpinned_image")
    key = deployment_ref(env, app)
    source = "observed-" + digest([key, compose, unit])[:20]
    upstream = dict(kind="manual", repository=repo, label=repo)
    origin = dict(kind="manual", repository=repo, verified=False, sha256=image[7:],
                  artifact=image, label="实际运行的容器镜像")
    proof = dict(unit=unit, digest=image, repository=repo)
    if "commit" in request:
        commit = request["commit"]
        require(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit), "invalid_github_revision")
        upstream["ref"] = origin["commit"] = proof["commit"] = commit
    with db.atomic():
        site, stamp = _baseline(db, env, app, compose, unit, key, source)
    fact = live_inventory.capture_container(compose, unit)
    require(fact["digest"] == image, "image_changed")
    require(fact["state"] == "match" and fact["ready"] is True and fact["files"] == [], "health_failed")
    obs = dict(project=compose, identity=fact["identity"], files=[])
    slot = dict(project=app, checks={}, adopt_only=True, capabilities=[unit],
                units={unit: dict(provider="docker", observation=obs)})
    doc = dict(version=1, project=app,
               artifacts={unit: dict(kind="image", source="offline", image=image, version=image[7:])},
               units={unit: dict(provider="docker", artifact=unit)})
    raw = (compact(doc) + "\n").encode()
    fingerprint = digest({_MANIFEST: [0, hashlib.sha256(raw).hexdigest()]})
    base = db.path / "handoff"
    require(base.resolve() == base and base.is_absolute() and not any(
        base.is_relative_to(r["path"]) for src in site.get("sources", {}).values()
        for r in src.get("revisions", {}).values() if r.get("path")), "invalid_path")
    path = base / fingerprint
    version = "image-" + image[7:19]
    config = dict(project=app, current=version, manifest=_MANIFEST, upstream=upstream, provenance={image: proof},
                  revisions={version: dict(path=str(path), digest=fingerprint, origin=origin)})
    row = dict(environment=env, name=app, compose=compose, service=unit, slot=slot, source=source, config=config)
    approval = digest([stamp, row, fact])
    result = dict(deployment=key, application=app, environment=env, compose=compose, service=unit,
                  source=source, image=image, fingerprint=approval, recorded=False)
    with db.atomic():
        require(_baseline(db, env, app, compose, unit, key, source)[1] == stamp, "stale_observation")
        if apply is None:
            return result
        require(apply == approval, "stale_observation")
        _stage(path, raw, fingerprint)
        attach(site, {key: row})
        project = dict(project=app, source=source, manifest=_MANIFEST, revision=1)
        candidate = runtime.resolve(site, project, version)
        candidate["artifacts"] = {unit: image}
        rid = "rel-" + digest(candidate)[:32]
        require(not db.get("release", rid, False), "handoff_conflict")
        at = now()
        release = dict(candidate, release_id=rid, created=at)
        dep = dict(project=app, name=app, environment=env, deployment=key, revision=1, version=version,
                   release_id=rid, versions={rid: {}}, bindings={}, reservations={}, capabilities=[unit],
                   policy={}, policy_revision=0, state="running", health="healthy", observed_at=at)
        facts = {unit: fact}
        db.put("compose_registration", key, dict(row, at=at, fingerprint=approval))
        db.put("project", app, project)
        db.put("release", rid, release)
        db.put("deployment", key, dep)
        db.put("adoption", key, dict(at=at, scope=adoption.scope(site, dep, release), fingerprint=approval,
                                      facts=digest(facts), units=adoption._units(release, facts),
                                      **adoption.container_proof(facts)))
    return dict(result, recorded=True)
