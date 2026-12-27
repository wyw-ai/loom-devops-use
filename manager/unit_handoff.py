"""Prepare independent catalog entries for verified local OIC installations.

Only content-addressed manifest files may be materialized here. The caller
owns the transaction, checks consumers and removes the old writer before
activating any new slot. No install, probe, restart or site write occurs.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
import re

from manager.plan import deployment_ref
from manager.provenance import unit_digests
from manager.units import slot_for
from providers import runtime
from providers.github import canonical
from sdk.contract import Refusal, compact, digest, label, require
from sdk.manifest import snapshot


_MANIFEST = "deploy/deployment.json"
_SHA = re.compile("[a-f0-9]{64}")


def _parent(site, dep, release):
    slot = slot_for(site, dep)
    source = site["sources"][release["source"]]
    spec = release["spec"]
    doc = spec["document"]
    require(dep["state"] == "running" and not release.get("pruned")
            and dep["release_id"] == release["release_id"]
            and dep["version"] == release["revision"]
            and dep["project"] == release["project"] == source["project"] == doc["project"]
            and dep["deployment"] != site.get("self_deployment_ref"), "bad_release")
    require(dep.get("replicas", 1) == 1 and not any(dep.get(k) for k in (
        "data", "resources", "reservations", "ingress", "policy", "bindings", "capabilities",
        "consumers", "rolling", "allocations", "entry_routes"
    )), "handoff_in_use")
    require(set(slot) <= {"project", "units", "checks", "adopt_only", "max_replicas"}
            and not slot.get("checks") and slot.get("max_replicas", 1) == 1
            and set(spec) <= {"sequence", "templates", "document"} and not spec.get("templates")
            and type(doc["version"]) is int and doc["version"] == 1
            and not doc.get("dependencies") and not doc.get("endpoints")
            and set(doc) <= {"project", "maintenance", "artifacts", "units", "version",
                             "dependencies", "endpoints"}
            and set(doc.get("maintenance", {})) <= {"on_failure", "verify", "before_update"}
            and doc.get("maintenance", {}).get("on_failure", "pause") in ("pause", "rollback")
            and not doc.get("maintenance", {}).get("verify")
            and not doc.get("maintenance", {}).get("before_update"), "handoff_in_use")
    sequence = spec["sequence"]
    require(isinstance(sequence, list) and len(sequence) == len(set(sequence)) > 1
            and set(sequence) == set(doc["units"]) == set(slot["units"]), "topology_changed")
    artifacts = [u["artifact"] for u in doc["units"].values()]
    require(len(artifacts) == len(set(artifacts))
            and set(artifacts) == set(doc["artifacts"]) == set(release["artifacts"]),
            "topology_changed")
    for name, unit in doc["units"].items():
        item = doc["artifacts"][unit["artifact"]]
        require(set(unit) <= {"provider", "artifact", "requires", "bindings", "ready"}
                and set(item) == {"kind", "package", "source", "version"}
                and not any(unit.get(k) for k in ("requires", "bindings", "ready"))
                and unit["provider"] == slot["units"][name]["provider"] == "oic"
                and item["kind"] == "oiapp" and item["source"] == "offline",
                "dependent_unit")
    return slot, source, doc


def _approved(conf, item, fact, expected):
    require(expected and _SHA.fullmatch(expected) and expected == item["version"]
            and fact.get("state") == "match" and fact.get("ready") is True
            and fact.get("rollback_verified") is True and fact.get("digest") == expected,
            "release_not_proven")
    require(conf.get("local") and not item["package"].startswith("bundle:")
            and set(conf) <= {"provider", "local", "instance", "config", "package", "releases",
                              "adoption"}, "unsupported_unit")
    if fact.get("ownership") == "adoption":
        require(conf.get("adoption") == dict(sha256=fact["package_sha256"],
                                              revision=fact["revision"]), "stale_observation")


def _provenance(source, name, pin, fact):
    """Keep historical attribution separate from a verified update feed."""
    past = source.get("provenance", {}).get(pin, {})
    require(past.get("unit", name) == name and past.get("digest", pin) == pin,
            "provenance_conflict")
    record = dict(unit=name, digest=pin)
    proof = dict(kind="manual", verified=False, label="已接管的本地 OIC 制品")
    if past.get("repository"):
        proof["repository"] = record["repository"] = canonical(past["repository"])
    if past.get("commit"):
        require(re.fullmatch("[a-f0-9]{40}", past["commit"]), "invalid_github_revision")
        proof["commit"] = record["commit"] = past["commit"]
    if past.get("version") and re.fullmatch(r"[a-zA-Z0-9._+-]{1,128}", str(past["version"])):
        record["version"] = str(past["version"])
    if past.get("release_id"):
        record["previous_release_id"] = label(past["release_id"])
    if fact.get("package_sha256"):
        require(_SHA.fullmatch(fact["package_sha256"]), "invalid_package")
        record["package_sha256"] = fact["package_sha256"]
    if past.get("package_sha256") and past["package_sha256"] != fact.get("package_sha256"):
        require(_SHA.fullmatch(past["package_sha256"]), "invalid_package")
        record["historical_package_sha256"] = past["package_sha256"]
    return proof, record


def _stage(root, raw, fingerprint):
    """Replays may reuse identical snapshots, never repair or overwrite them."""
    file = root / _MANIFEST
    require(file.resolve() == file, "invalid_path")
    if not root.exists():
        root.mkdir(mode=0o700, parents=True)
        file.parent.mkdir(mode=0o700)
        with file.open("xb") as stream:
            stream.write(raw)
    require(file.is_file() and file.stat().st_size == len(raw) and file.read_bytes() == raw
            and snapshot(root) == fingerprint, "source_changed")


def _check_owner(site, current, name, conf):
    local = conf["local"]
    for env in site["environments"].values():
        for slot in env.get("slots", {}).values():
            for other, peer in slot.get("units", {}).items():
                if (slot is current and other == name) or not peer.get("local"):
                    continue
                target = peer["local"]
                if (target.get("config") == local["config"] or
                        (target.get("host"), target.get("channel")) == (local["host"], local["channel"])):
                    require(peer.get("instance") != conf["instance"] and peer.get("package") != conf["package"],
                            "duplicate_owner")


def _split(site, dep, release, facts, units, base):
    slot, source, doc = _parent(site, dep, release)
    require(isinstance(units, (list, tuple, dict)) and units and len(units) == len(set(units))
            and set(units) <= doc["units"].keys() and set(units) <= facts.keys(), "invalid_units")
    require(base.is_absolute() and base.resolve() == base, "invalid_path")
    for src in site["sources"].values():
        for row in src.get("revisions", {}).values():
            if row.get("path"):
                require(not base.is_relative_to(Path(row["path"])), "invalid_path")
    for conf in slot["units"].values():
        for path in conf.get("releases", {}).values():
            if isinstance(path, str):
                require(not base.is_relative_to(Path(path).parent), "invalid_path")
    env = site["environments"][dep["environment"]]
    reserved = {s["project"] for s in site["sources"].values()}
    pins = unit_digests(release)
    additions = dict(sources={}, slots={})
    records = dict(project={}, release={}, deployment={})
    planned = []
    for name in sorted(units):
        label(name)
        conf = slot["units"][name]
        unit = doc["units"][name]
        artifact = unit["artifact"]
        item = doc["artifacts"][artifact]
        fact = facts[name]
        pin = pins.get(name)
        _approved(conf, item, fact, pin)
        _check_owner(site, slot, name, conf)
        app = label(units[name] if isinstance(units, dict) else item["package"])
        key = "handoff-" + digest([dep["deployment"], name, app])[:20]
        require(app not in reserved and app not in env["slots"] and app not in records["project"]
                and key not in site["sources"] and key not in additions["sources"], "handoff_conflict")
        version = "local-" + pin
        model = dict(project=app, source=key, manifest=_MANIFEST, revision=1)
        child = dict(version=1, project=app, units={name: dict(provider="oic", artifact=label(artifact))},
                     artifacts={artifact: item},
                     maintenance=doc.get("maintenance", {}))
        raw = (compact(child) + "\n").encode()
        fingerprint = digest({_MANIFEST: [0, hashlib.sha256(raw).hexdigest()]})
        root = base / fingerprint
        proof, trace = _provenance(source, name, pin, fact)
        row = dict(path=str(root), digest=fingerprint, origin=proof)
        location = dict(kind="manual", label="已接管的本地制品")
        if proof.get("repository"):
            location.update(repository=proof["repository"], label=proof["repository"])
            if proof.get("commit"):
                location["ref"] = proof["commit"]
        additions["sources"][key] = dict(project=app, current=version, manifest=_MANIFEST,
                                        upstream=location, revisions={version: row},
                                        provenance={pin: trace})
        additions["slots"][app] = dict(project=app, checks={}, adopt_only=True,
                                       units={name: deepcopy(conf)})
        records["project"][app] = model
        runtime.config_for(additions, app, dict(project=app, spec=dict(document=child)))
        planned.append((name, app, root, raw, fingerprint, version, artifact, pin))
    for name, app, root, raw, fingerprint, version, artifact, pin in planned:
        _stage(root, raw, fingerprint)
        candidate = runtime.resolve(additions, records["project"][app], version)
        runtime.config_for(additions, app, candidate)
        candidate["artifacts"] = {artifact: pin}
        require(unit_digests(candidate) == {name: pin}, "release_not_proven")
        rid = "rel-" + digest(candidate)[:32]
        did = deployment_ref(dep["environment"], app)
        require(did != dep["deployment"] and rid != dep["release_id"], "handoff_conflict")
        records["release"][rid] = dict(candidate, release_id=rid, created=release["created"])
        records["deployment"][did] = dict(
            project=app, name=app, environment=dep["environment"], deployment=did, revision=1,
            version=version, release_id=rid, versions={rid: {}}, bindings={}, reservations={},
            capabilities=[], policy={}, policy_revision=0, state="running", health="healthy",
            observed_at=dep["observed_at"])
    return additions, records


def split(site, dep, release, facts, units, base):
    """Prepare one app per selected unit. A mapping may supply explicit app names."""
    try:
        return _split(site, dep, release, facts, units, Path(base))
    except Refusal:
        raise
    except (OSError, RuntimeError):
        raise Refusal("handoff_snapshot_unavailable") from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Refusal("invalid_handoff_record") from None
