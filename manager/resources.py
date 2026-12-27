"""Resolve environment capabilities at preview. Only the executor touches credentials."""
from collections import Counter
import re

from providers import allocations
from sdk.contract import Refusal, digest, fields, label, require
from sdk.manifest import bindings


def resource_ref(db, environment, key, name):
    return "res-" + digest([str(db.site_id), environment, key, label(name)])[:24]


def _offers(db, env, members, environment):
    for key, d in members.items():
        if d["environment"] != environment or d["state"] == "removed":
            continue
        slot = env.get("slots", {}).get(d["name"], {})
        if slot.get("project") != d["project"]:
            continue
        for name, conf in slot.get("provides", {}).items():
            ref = resource_ref(db, environment, key, name)
            yield ref, name, d, conf


def _config(offer):
    return {k: v for k, v in offer.items() if k not in ("capacity", "capabilities", "outputs")}


def _health(d):
    return d.get("health", "unknown") if d["state"] == "running" else d["state"]


def _authorized(grant, ref, owner):
    return grant.sees(owner) and grant.has("resources", ref) and grant.has("allocations", ref)


def catalog(db, env, environment, members, grant):
    """Only the public side of a provider and authorized consumers cross this boundary."""
    rows = []
    for key, item in env.get("resources", {}).items():
        if grant.has("resources", key):
            users = [k for k, d in members.items() if d["environment"] == environment and grant.sees(d)
                     and any(b.get("ref") == key for b in d["bindings"].values())]
            rows.append(dict(ref=key, kind="resource", name=key, consumers=users, allocations=[],
                             capabilities=item.get("capabilities", []), health=item.get("health", "unknown")))
    records = list(db.all("allocation").values())
    for ref, name, d, conf in _offers(db, env, members, environment):
        if not grant.sees(d) or not grant.has("resources", ref):
            continue
        owned = [a for a in records if a["ref"] == ref]
        visible = [{k: a[k] for k in ("allocation", "consumer", "dependency", "state")}
                   for a in owned if grant.has("allocations", ref)
                   and grant.sees(dict(project=a["project"], deployment=a["consumer"], environment=environment))]
        rows.append(dict(ref=ref, kind="provider", name=name, provider=d["deployment"],
                         provider_name=d["name"], capabilities=conf["capabilities"],
                         health=_health(d), capacity=conf["capacity"], used=len(owned),
                         consumers=sorted({a["consumer"] for a in visible if a["state"] == "active"}),
                         allocations=visible))
    return rows


def _identity(db, ref, consumer, dependency):
    return "alloc-" + digest([str(db.site_id), ref, consumer, dependency])[:24]


def resolve(db, env, members, grant, dep, spec, overrides):
    from manager import sharing
    environment, consumer = dep["environment"], dep["deployment"]
    doc = spec["document"]
    deps = doc.get("dependencies", {})
    require(type(overrides) is dict and set(overrides) <= deps.keys(), "unknown_binding")
    opts = {k: {f: b[f] for f in ("mode", "ref") if f in b}
            for k, b in dep["bindings"].items() if k in deps}
    opts.update(overrides)
    requests = sharing.preferences(db, env, dep, deps, opts)
    direct = {k: v for k, v in deps.items() if not v.get("allocate")}
    peers = {k: d for k, d in members.items() if d["environment"] == environment
             and k != consumer and d["state"] == "running" and grant.sees(d)}
    def visible(k):
        return k in peers or grant.has("resources", k)
    external = {}
    for key, resource in env.get("resources", {}).items():
        owner = resource.get("deployment")
        if owner is not None:
            if owner not in peers or peers[owner].get("taken_over"):
                continue
            resource = dict(resource, health=_health(peers[owner]))
        external[key] = resource
    selected, totals = bindings(dict(spec, document=dict(doc, dependencies=direct)),
                                {k: b for k, b in opts.items() if k in direct},
                                dict(env, resources=external), peers, visible, auto=True)
    for key, item in selected.items():
        if item.get("ref") and deps[key]["kind"] != "deployment":
            require(grant.has("resources", item["ref"]), "binding_denied")
            owner = external.get(item["ref"], {}).get("deployment")
            if owner:
                item["provider"] = owner
    if len(direct) == len(deps):
        return sharing.verify(db, env, members, grant, selected, requests), totals
    require("shared" in env.get("modes", []) and grant.has("modes", "shared"), "mode_denied")
    offers = list(_offers(db, env, members, environment))
    records = db.all("allocation")
    owned = {}
    for a in records.values():
        if a["consumer"] == consumer:
            require(a["dependency"] not in owned, "allocation_review_required")
            owned[a["dependency"]] = a
    occupied = Counter(a["ref"] for a in records.values())
    for key, requirement in deps.items():
        if key in direct:
            continue
        caps = set(requirement["capabilities"])
        require(caps, "invalid_capabilities")
        choice = opts.get(key, env.get("bindings", {}).get(key, {"mode": "shared"}))
        fields(choice, "mode", "ref")
        require(choice["mode"] == "shared", "mode_denied")
        requested = label(choice["ref"]) if "ref" in choice else None
        # An empty deployment slot can still own retained data. Never silently
        # replace it when another provider is available or a grant is revoked.
        prior = owned.get(key)
        if prior:
            require(prior["project"] == dep["project"]
                    and prior["state"] in ("active", "retained")
                    and requested in (None, prior["ref"]), "allocation_review_required")
            requested = prior["ref"]
        candidates, full, partial = [], False, []
        for ref, name, d, conf in offers:
            if (d["deployment"] == consumer or requested and requested != ref
                    or not _authorized(grant, ref, d) or _health(d) != "healthy"
                    or d.get("taken_over")):
                continue
            if not caps.issubset(conf["capabilities"]):
                if caps.intersection(conf["capabilities"]):
                    partial.append(dict(provider_name=d["name"], missing=sorted(caps.difference(conf["capabilities"]))))
                continue
            aid = _identity(db, ref, consumer, key)
            record = records.get(aid)
            require(type(conf["capacity"]) is int and conf["capacity"] > 0, "invalid_capacity")
            if not record and occupied[ref] >= conf["capacity"]:
                full = True
                continue
            candidates.append((dict(mode="shared", ref=ref, provider=d["deployment"],
                                    provider_name=d["name"], name=name), conf, aid, record))
        if not candidates:
            missing = partial[0]["missing"] if len(partial) == 1 and not full else sorted(caps)
            raise Refusal("quota_exceeded" if full else "binding_unavailable" if requested
                          else "missing_resource", dependency=key, missing=missing if not full else [],
                          required_capabilities=sorted(caps), partial=partial[:5],
                          **({"needs_allocation": True} if not requested else {}))
        if len(candidates) != 1:
            raise Refusal("binding_required", dependency=key, candidates=[c[0] for c in candidates])
        item, conf, aid, record = candidates[0]
        allocations.validate(_config(conf))
        if record:
            require(record["project"] == dep["project"] and record["state"] in ("retained", "active")
                    and record["config"] == digest(_config(conf)), "allocation_review_required")
            require((record["state"] == "active") ==
                    (dep["bindings"].get(key, {}).get("allocation") == aid), "allocation_review_required")
        else:
            require(key not in dep["bindings"], "binding_change_requires_handoff")
            occupied[item["ref"]] += 1
        selected[key] = dict(mode="shared", ref=item["ref"], provider=item["provider"], allocation=aid)
    return sharing.verify(db, env, members, grant, selected, requests), totals


def check_existing(db, env, members, grant, dep, *, releasing=False):
    if not releasing and any("share" in b for b in dep["bindings"].values()):
        # A restart or scale-out uses the same provider, contract and output
        # identity as the accepted release. Never bind again by display name.
        spec = db.get("release", dep["release_id"])["spec"]
        selected, _ = resolve(db, env, members, grant, dep, spec, {})
        require(selected == dep["bindings"], "binding_change_requires_handoff")
        require(all(grant.has("modes", b["mode"]) for b in selected.values()), "binding_denied")
    managed = {k: b for k, b in dep["bindings"].items() if "allocation" in b}
    if not managed:
        return
    offers = {r: (d, conf) for r, _, d, conf in _offers(db, env, members, dep["environment"])}
    for key, b in managed.items():
        ref = b["ref"]
        require(ref in offers, "binding_unavailable")
        owner, conf = offers[ref]
        require(_authorized(grant, ref, owner) and grant.has("modes", b["mode"]), "binding_denied")
        rec = db.get("allocation", b["allocation"], False)
        require(rec and rec["state"] == "active" and rec["config"] == digest(_config(conf))
                and rec["project"] == dep["project"] and rec["ref"] == ref
                and rec["allocation"] == _identity(db, ref, dep["deployment"], key),
                "allocation_review_required")
        if not releasing:
            require(_health(owner) == "healthy" and _path(db, rec["allocation"]).is_file(),
                    "binding_unavailable")
        allocations.validate(_config(conf))


def describe(db, selected, members, *, release=False):
    rows = []
    for key, b in selected.items():
        row = dict(b, dependency=key, action="release" if release else "bind")
        if "allocation" in b:
            old = db.get("allocation", b["allocation"], False)
            row.update(provider_name=members[b["provider"]]["name"],
                       action="retain" if release else "reuse" if old else "allocate")
        rows.append(row)
    return rows


def protect(db, ref, members, removing):
    require(not any(b.get("ref") == ref or b.get("provider") == ref
                    for d in members.values() for b in d["bindings"].values()), "dependency_in_use")
    require(not any(a["provider"] == ref and (removing or a["state"] != "retained")
                    for a in db.all("allocation").values()), "dependency_in_use")


def _path(db, aid):
    require(re.fullmatch(r"alloc-[0-9a-f]{24}", aid), "invalid_allocation")
    return db.path / "allocations" / (aid + ".url")


def runtime_slot(db, slot, dep, release):
    """Derived at execution only. Never persist a host path in a plan, deployment or receipt."""
    needed = {k: b["allocation"] for k, b in dep["bindings"].items() if "allocation" in b}
    if not needed:
        return slot
    files, used = {}, set()
    for name, u in release["spec"]["document"]["units"].items():
        for alias, key in u.get("bindings", {}).items():
            if key not in needed:
                continue
            conf = slot["units"][name]
            path = str(_path(db, needed[key]))
            require(u["provider"] == "native" or
                    (u["provider"] == "docker" and "members" not in conf
                     and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", alias)
                     and not re.search(r'[,"\x00-\x1f]', path)), "binding_delivery_unsupported")
            files.setdefault(name, {})[alias] = path
            used.add(key)
        require(len({k.upper() for k in files.get(name, {})}) == len(files.get(name, {})),
                "binding_name_conflict")
    require(used == set(needed), "unused_allocation")
    return dict(slot, _binding_files=files)


def provision(db, site, dep, operation, *, release=False):
    managed = [(k, b) for k, b in dep["bindings"].items() if "allocation" in b]
    if not managed:
        return
    env = dep["environment"]
    offers = {r: conf for r, _, _, conf in _offers(db, site["environments"][env],
                                                  db.all("deployment"), env)}
    for key, b in reversed(managed) if release else managed:
        aid = b["allocation"]
        require(aid == _identity(db, b["ref"], dep["deployment"], key), "invalid_allocation")
        prior = db.get("allocation", aid, False)
        if release and (not prior or prior["state"] == "retained"):
            continue
        require(b["ref"] in offers, "binding_unavailable")
        conf = _config(offers[b["ref"]])
        require(not prior or prior["project"] == dep["project"] and prior["config"] == digest(conf),
                "allocation_review_required")
        record = dict(allocation=aid, ref=b["ref"], provider=b["provider"],
                      consumer=dep["deployment"], project=dep["project"], environment=env,
                      dependency=key, operation=operation, config=digest(conf))
        known = bool(prior and (prior["state"] in ("active", "retained") or prior.get("known")))
        pending = dict(record, known=known, state="releasing" if release else "preparing")
        db.put("allocation", aid, pending)
        try:
            (allocations.release if release else allocations.prepare)(
                conf, aid, _path(db, aid), existing=known or release)
        except Exception:
            db.put("allocation", aid, dict(pending, state="unknown"))
            raise
        db.put("allocation", aid, dict(record, state="retained" if release else "active"))
