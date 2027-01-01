"""Resolve existing services before planning any installation.

Checking that a service is running is not a grant to manage it or connect
consumers to it. Binding and allocation still go through manager.resources.
"""
import re
from typing import NamedTuple

from manager import adoption, catalog as links, resources
from manager.options import Catalog
from providers.github import canonical
from sdk.contract import Refusal, digest, require


class _Instance(NamedTuple):
    kind: str
    name: str
    ready: bool
    identity: object  # Never returned, only used to derive an opaque selection.
    public: dict


def _same_repo(a, b):
    try:
        return canonical(a).casefold() == canonical(b).casefold()
    except Refusal:
        return False


def _official(entry):
    return entry.get("official") is True and entry.get("source", {}).get("official") == entry["id"]


def matches(source, entry, manifest):
    """Compare trusted site metadata to a store descriptor, never project names."""
    descriptor = entry.get("source", {})
    key = source.get("store_key")
    if key and key != entry.get("key"):
        return False
    if _official(entry) and links.official_id(source) == entry["id"]:
        return True
    upstream = source.get("upstream", {})
    row = source.get("revisions", {}).get(source.get("current"), {})
    if image := descriptor.get("image"):
        return image == (source.get("store_image") or row.get("image_ref") or upstream.get("image"))
    if not _same_repo(upstream.get("repository"), descriptor.get("repository")):
        return False
    if descriptor.get("manifest"):
        return descriptor["manifest"] == manifest
    # An omitted manifest must not alias every application in a monorepo.
    discovery = row.get("discovery", {})
    return bool(key) or (discovery.get("application") == entry["id"]
                         and discovery.get("manifest") == manifest and bool(manifest))


def _observed(source, entry, slot, release):
    """Compose handoff creates a synthetic manifest. Check the captured unit and digest."""
    unit = entry["id"]
    pin = release.get("artifacts", {}).get(unit)
    if (not isinstance(pin, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin)
            or len(release["artifacts"]) != 1 or not slot.get("adopt_only")):
        return False
    proof = source.get("provenance", {}).get(pin, {})
    repo = entry.get("source", {}).get("repository")
    return (proof.get("unit") == unit and proof.get("digest") == pin
            and _same_repo(repo, proof.get("repository"))
            and _same_repo(repo, source.get("upstream", {}).get("repository"))
            and slot.get("units", {}).get(unit, {}).get("observation") is not None)


def _ready(cat, dep):
    if (dep.get("state") != "running" or dep.get("health") != "healthy"
            or dep.get("handed_off") or dep.get("taken_over")):
        return False
    slot = cat.site["environments"][dep["environment"]].get("slots", {}).get(dep["name"], {})
    if slot.get("project") != dep["project"]:
        return False
    review = adoption.describe(cat.db, cat.site, cat.grant, dep, summary=True)
    if not review:
        return not any("observation" in unit for unit in slot.get("units", {}).values())
    # The registered health can outlive the verified identity. Reuse needs a
    # current match, but does not require permission or a recipe to replace it.
    return (review["state"] == "verified" and review["unit_count"] > 0
            and not {"unit_unavailable", "source_conflict"}.intersection(review["blockers"]))


def _states(cat, environment, cache):
    if "links" not in cache:
        cache["instances"] = {}
        cache["links"] = links.official_status(cat.site, cat.grant, dict(environment=environment),
                                                instances=cache["instances"])["states"]
    return cache["links"]


def _aliases(cat, env, environment, entry):
    if not _official(entry) or not links._can_view(cat.grant, environment):
        return {}
    return {digest(link["container"]): key for key, link in links._links(env)
            if link["official"] == entry["id"] and "container" in link}


def _deployments(cat, environment, entry, binding, cache, claimed):
    env = cat.site["environments"][environment]
    slots = env.get("slots", {})
    aliases = _aliases(cat, env, environment, entry)
    releases = cache.setdefault("releases", {})
    for ref, dep in cat.deps.items():
        app = dep["project"]
        if dep["environment"] != environment or app not in cat.apps:
            continue
        project = cat.apps[app]
        src = project["source"]
        if src not in cat.sources or cat.sources[src]["project"] != app or binding and src != binding:
            continue
        source = cat.site["sources"][src]
        slot = slots.get(dep["name"], {})
        direct = binding or matches(source, entry, project.get("manifest"))
        if not direct and not slot.get("adopt_only"):
            continue
        rid = dep.get("release_id")
        if rid and rid not in releases:
            releases[rid] = cat.db.get("release", rid, False)
        release = releases.get(rid) or {}
        proof = None
        units = slot.get("units", {})
        observed = len(units) == 1 and "observation" in next(iter(units.values()))
        if aliases and observed and slot.get("adopt_only"):
            records = cache.setdefault("observations", {})
            if ref not in records:
                records[ref] = (cat.db.get("adoption", ref, False) or {}).get("container", {})
            receipt = records[ref]
            target = receipt.get("target")
            if target in aliases:
                # Once an observed deployment owns this target, a stale receipt
                # or an identically named replacement cannot revive it as a link.
                claimed.add(target)
                proof = receipt
        if not direct and not proof and not _observed(source, entry, slot, release):
            continue
        valid = (release.get("source") == src and release.get("project") == app
                 and release.get("release_id", rid) == rid and release.get("revision")
                 and release.get("manifest", project.get("manifest")) == project.get("manifest")
                 and _ready(cat, dep))
        meta = dict(application=app, deployment=ref, slot=dep["name"], source=src,
                    revision=release.get("revision"), release_id=rid)
        if observed:
            meta["management"] = "observe"
        if proof:
            states = _states(cat, environment, cache)
            valid = (valid and states.get(aliases[target]) == "running"
                     and proof.get("instance") and cache["instances"].get(target) == proof["instance"]
                     and source.get("store_key", entry.get("key")) == entry.get("key")
                     and source.get("official", entry["id"]) == entry["id"])
        yield _Instance("deployment", app + " / " + dep["name"], bool(valid),
                        [meta, proof] if proof else meta, meta)


def _resources(cat, env, environment, entry):
    for key, resource in env.get("resources", {}).items():
        if not cat.grant.has("resources", key):
            continue
        if resource.get("store_key"):
            if resource["store_key"] != entry.get("key"):
                continue
        elif not _official(entry) or entry["id"] not in resource.get("capabilities", []):
            continue
        ready = resource.get("health") == "healthy"
        owner = resource.get("deployment")
        if owner:
            dep = cat.deps.get(owner)
            if not dep or dep["environment"] != environment:
                continue
            ready = _ready(cat, dep)
        yield _Instance("resource", key, ready, [key, resource], {})
    if _official(entry):
        for ref, name, owner, offer in resources._offers(cat.db, env, cat.deps, environment):
            if cat.grant.has("resources", ref) and entry["id"] in offer.get("capabilities", []):
                yield _Instance("resource", owner["name"] + " / " + name, _ready(cat, owner),
                                [ref, owner.get("release_id"), offer], {})


def _linked(cat, env, environment, entry, cache, claimed):
    if not _official(entry) or not links._can_view(cat.grant, environment):
        return
    for key, link in links._links(env):
        if link["official"] != entry["id"]:
            continue
        if "container" in link and digest(link["container"]) in claimed:
            continue
        states = _states(cat, environment, cache)
        yield _Instance("link", link["name"], states.get(key) == "running", [key, link], {})


def _step(cat, environment, entry, mode, selection, cache, placement=None):
    env = cat.site["environments"][environment]
    binding = env.get("store_bindings", {}).get(entry.get("key"))
    step = dict(id=entry["id"], name=entry["name"], kind="app", state="blocked")
    claimed = set()
    managed = list(_deployments(cat, environment, entry, binding, cache, claimed))
    if managed and mode != "install":
        # A historical observation can't be used as a build recipe.
        if any(env["slots"].get(row.public["slot"], {}).get("adopt_only") for row in managed):
            return dict(step, code="deployment_review_required",
                        hint="已发现原地接管的服务，请在应用详情核对更新来源和回滚条件。")
        return None  # Only the normal release path can change managed services.
    rows = [r for r in managed if r.ready]
    conflict = bool(managed and not rows)
    found = bool(managed)
    if not rows and not binding:
        external = list(_resources(cat, env, environment, entry))
        rows = [r for r in external if r.ready]
        if not rows:
            external.extend(_linked(cat, env, environment, entry, cache, claimed))
            rows = [r for r in external if r.ready]
        found = found or bool(external)
    prefix = [str(cat.db.site_id), cat.grant.actor, environment, entry.get("key"), binding]
    choices = {"reuse-" + digest([prefix, row.kind, row.identity])[:28]: row for row in rows}
    strategy = "auto"
    if placement is not None:
        strategy = placement["strategy"]
        placement["candidates"] = [dict(ref=ref, name=row.name) for ref, row in choices.items()]
        step["placement"] = placement
        if strategy == "new":
            return None
        selection = placement.get("ref", selection)
    if not found and not (selection and selection.startswith("reuse-")):
        if strategy == "reuse":
            return dict(step, code="store_reuse_required", hint="当前环境没有可复用的实例。请改选自动或独立新建。")
        return None
    if len(choices) > 1:
        step["candidates"] = [dict(ref=ref, name=row.name) for ref, row in choices.items()]
    if selection:
        if selection not in choices:
            return dict(step, code="stale_option", hint="已选实例不可用或已变更，请重新预览并选择。")
        step["selected"] = selection
        choices = {selection: choices[selection]}
    if not choices:
        return dict(step, code="deployment_review_required",
                    hint="发现已有服务，但未确认健康。请先检查运行状态和来源，避免重复安装。")
    if mode == "update":
        return dict(step, code="store_external_service",
                    hint="已发现外部服务。请在原管理端更新，或先核对并接管已有部署。")
    kind = rows[0].kind
    if (kind == "deployment" or strategy == "reuse") and len(choices) > 1:
        return dict(step, code="select_existing_service", hint="存在多个可复用实例。请从 placement.candidates 中选择一个 ref。")
    if placement is not None and len(choices) == 1:
        placement["ref"] = next(iter(choices))
    names = "、".join(row.name for row in choices.values())
    if kind == "deployment":
        step.update(next(iter(choices.values())).public)
        hint = f"复用已有健康部署 {names}，保留当前版本。"
        if step.get("management") == "observe":
            hint += "该部署仅可观测，更新前需核实来源、运行配置和回退方案。"
    else:
        if kind == "resource" and len(choices) == 1:
            step["_resource"] = next(iter(choices.values())).identity[0]
        label = "共享资源" if kind == "resource" else "外部服务"
        hint = f"已确认{label} {names} 可用。仅核对运行状态，不接管或更改连接。"
        if conflict:
            hint += "受管部署记录仍需核对，请在应用详情检查健康状态和来源。"
    descriptor = {k: entry[k] for k in ("id", "name", "source", "key", "official") if k in entry}
    return dict(step, state="reuse", hint=hint,
                _reuse=dict(entry=descriptor, refs=sorted(choices), kind=kind))


def resolve(catalog, environment, entries, mode, selections, placements=None):
    cache, result = {}, {}
    for entry in entries:
        key = entry["id"]
        step = _step(catalog, environment, entry, mode, selections.get(key), cache,
                     (placements or {}).get(key))
        if step:
            result[key] = step
    return result


def _references(cat, environment, step, need, caps):
    """Yield concrete resource/deployment references, never public selection tokens."""
    env = cat.site["environments"][environment]
    ref, resource = step.get("deployment"), step.get("_resource")
    slot = env.get("slots", {}).get(step.get("slot"), {})
    if need["kind"] == "deployment":
        if (ref and need.get("project", step["application"]) == step["application"]
                and caps.issubset(slot.get("capabilities", []))):
            yield dict(mode="shared", ref=ref)
    elif need.get("allocate"):
        for key, offer in slot.get("provides", {}).items():
            if caps.issubset(offer.get("capabilities", [])):
                yield dict(mode="shared", ref=resources.resource_ref(cat.db, environment, ref, key))
        if resource:
            for key, _, _, offer in resources._offers(cat.db, env, cat.deps, environment):
                if key == resource and caps.issubset(offer["capabilities"]):
                    yield dict(mode="shared", ref=key)
    elif need["kind"] == "resource":
        for key, item in env.get("resources", {}).items():
            if ((key == resource or ref and item.get("deployment") == ref)
                    and cat.grant.has("resources", key) and caps.issubset(item.get("capabilities", []))):
                yield dict(mode=item.get("mode", "shared"), ref=key)


def bind(cat, environment, consumer, spec, providers, requires):
    """Respect a chosen provider even if the environment has another healthy match."""
    bindings, waiting, matched = {}, {}, set()
    for key, need in spec["document"].get("dependencies", {}).items():
        if need["kind"] == "environment":
            continue
        caps = set(spec.get("templates", {}).get(key, {}).get("capabilities", need.get("capabilities", [])))
        for name, provider in providers.items():
            if name == consumer["id"] or not (caps or need.get("project") or name in requires):
                continue
            choices = list(_references(cat, environment, provider, need, caps))
            if not choices:
                # A fresh location can expose fewer services than a running
                # sibling. Falling back to that sibling would violate "new".
                project = provider.get("application")
                siblings = (dict(slot=d["name"], deployment=ref, application=project)
                            for ref, d in cat.deps.items()
                            if d["environment"] == environment and d["project"] == project)
                if (project and need.get("project") == project or
                        any(any(_references(cat, environment, s, need, caps)) for s in siblings)):
                    raise Refusal("store_binding_unconfirmed")
                continue
            require(len(choices) == 1 and key not in bindings, "ambiguous_provider")
            bindings[key] = choices[0]
            matched.add(name)
            if provider["state"] == "reuse":
                continue
            require(provider.get("_choice"), "store_binding_unconfirmed")
            ref = provider["deployment"]
            slot = cat.site["environments"][environment]["slots"][provider["slot"]]
            waiting[ref] = dict(project=provider["application"], environment=environment,
                                deployment=ref, name=provider["slot"], state="running", health="healthy",
                                capabilities=slot.get("capabilities", []))
    require(set(requires).intersection(providers) <= matched, "store_binding_unconfirmed")
    if bindings:
        consumer["_bindings"] = bindings
    return list(waiting.values())


def verify(db, site, grant, environment, step, *, cache=None):
    """Re-probe once per verification pass and fail closed on replacement or revocation."""
    if cache is None:
        cache = {}
    grant.check("status", dict(environment=environment))
    if "catalog" not in cache:
        cache["catalog"] = Catalog(db, site, grant)
    proof = step["_reuse"]
    current = _step(cache["catalog"], environment, proof["entry"], "install", step.get("selected"), cache)
    require(current and current.get("_reuse") == proof, "store_verification_failed")
