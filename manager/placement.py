"""Translate per-dependency intent into ordinary, revalidated runtime bindings."""
from collections import Counter
from pathlib import Path

from manager import resources, sharing
from sdk.contract import Refusal, fields, label, require


def isolated(db, env, environment, slot):
    """A removed deployment can still own data. Never repurpose its location."""
    from manager.plan import deployment_ref
    ref = deployment_ref(environment, slot)
    if db.get("deployment", ref, False):
        return False
    config = env.get("slots", {}).get(slot, {})
    if config.get("adopt_only") or any("observation" in u or "managed_compose" in u
                                       for u in config.get("units", {}).values()):
        return False
    paths = [Path(v).resolve() for v in config.get("data", {}).values()]
    return not any(a.is_relative_to(b) or b.is_relative_to(a)
                   for name, other in env.get("slots", {}).items() if name != slot
                   for a in paths for b in (Path(v).resolve() for v in other.get("data", {}).values()))


def _default(need):
    return need.get("mode", "shared" if need["kind"] == "deployment" or need.get("allocate") else "external")


def _existing(db, env, peers, grant, dep, need, caps, modes, retained):
    if need.get("allocate"):
        used = Counter(row["ref"] for row in retained.values())
        for ref, name, owner, conf in resources._offers(db, env, peers, dep["environment"]):
            if ("shared" in modes and resources._authorized(grant, ref, owner)
                    and caps <= set(conf["capabilities"])
                    and (used[ref] < conf["capacity"] or any(
                        a["consumer"] == dep["deployment"] and a["ref"] == ref for a in retained.values()))):
                yield dict(mode="shared", ref=ref, name=name, provider_name=owner["name"])
        return
    deployment = need["kind"] == "deployment"
    for ref, obj in (peers if deployment else env.get("resources", {})).items():
        owner = obj.get("deployment")
        if not deployment and (not grant.has("resources", ref) or owner and owner not in peers):
            continue
        mode = obj.get("mode", "shared")
        health = resources._health(peers[owner]) if owner else obj.get("health")
        if (mode in modes and mode in ("shared", "external") and health == "healthy"
                and not obj.get("taken_over") and caps <= set(obj.get("capabilities", []))
                and all(need[k] == obj.get(k) for k in ("project", "version") if k in need)):
            yield dict(mode=mode, ref=ref, name=obj.get("name") or ref)


def resolve(db, env, members, grant, dep, spec, requested):
    """The same checks run at approval and execution. No provisioning in preview."""
    deps = spec["document"].get("dependencies", {})
    require(type(requested) is dict and requested.keys() <= deps.keys(), "unknown_binding")
    if not deps:
        return {}, {}, []
    peers = {ref: d for ref, d in members.items() if ref != dep["deployment"]
             and d["environment"] == dep["environment"] and grant.sees(d)
             and resources._health(d) == "healthy" and not d.get("taken_over")}
    retained = db.all("allocation") if any(d.get("allocate") for d in deps.values()) else {}
    fixed = {}
    sharing.preferences(db, env, dep, deps, fixed)
    overrides, choices = {}, []
    for key, need in deps.items():
        value = requested.get(key, {})
        fields(value, "", "strategy mode ref")
        strategy = value.get("strategy", "auto")
        require(strategy in ("auto", "reuse", "new"), "invalid_strategy", dependency=key)
        if "ref" in value:
            label(value["ref"])
        template = spec.get("templates", {}).get(key, {})
        caps = set(template.get("capabilities", need.get("capabilities", [])))
        allowed = [m for m in need.get("allowed_modes", [_default(need)])
                   if m in env.get("modes", ["host"]) and grant.has("modes", m)]
        prior = dep["bindings"].get(key) or fixed.get(key)
        if not prior and need.get("allocate"):
            prior = next((a for a in retained.values() if a["consumer"] == dep["deployment"]
                          and a["dependency"] == key), None)
        candidates = [c for c in _existing(db, env, peers, grant, dep, need, caps, allowed, retained)
                      if not prior or c["ref"] == prior.get("ref")]
        options = ["auto"]
        if candidates:
            options.append("reuse")
        if not prior and ("dedicated" in allowed or
                          (need["kind"] != "environment" and _default(need) in allowed)):
            options.append("new")
        choices.append(dict(dependency=key, kind=need["kind"], strategy=strategy,
                            options=options, candidates=candidates, capabilities=sorted(caps)))
    try:
        for row in choices:
            key, strategy = row["dependency"], row["strategy"]
            need, candidates = deps[key], row["candidates"]
            value = dict(requested.get(key, {}))
            value.pop("strategy", None)
            if strategy == "new":
                require(not value, "invalid_strategy", dependency=key)
                require("new" in row["options"], "independent_unavailable", dependency=key)
                if need["kind"] != "environment":
                    raise Refusal("new_provider_required", dependency=key)
                value = dict(mode="dedicated")
            elif strategy == "reuse":
                matches = [c for c in candidates if all(c[k] == v for k, v in value.items())]
                require(matches, "reuse_unavailable", dependency=key)
                require(len(matches) == 1, "binding_required", dependency=key, candidates=matches)
                value = dict(mode=matches[0]["mode"], ref=matches[0]["ref"])
            if value:
                value.setdefault("mode", _default(need))
                overrides[key] = value
        selected, totals = resources.resolve(db, env, members, grant, dep, spec, overrides)
    except Refusal as failure:
        detail = failure.details
        detail["dependency_choices"] = choices
        key = detail.get("dependency")
        if key in deps and failure.code in ("missing_resource", "new_provider_required"):
            need = deps[key]
            if need["kind"] != "environment" and key not in fixed and key not in dep["bindings"]:
                detail["supply_for"] = {k: need[k] for k in ("kind", "project", "version", "allocate", "capabilities") if k in need}
        raise
    for row in choices:
        actual = selected[row["dependency"]]
        row.update({k: actual[k] for k in ("mode", "ref") if k in actual})
    return selected, totals, choices
