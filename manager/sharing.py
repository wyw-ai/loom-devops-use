"""Environment-owned bindings. Repositories can require a role, never assign it."""
from sdk.contract import Refusal, digest, label, require


def _role(env, name):
    require(isinstance(name, str) and name.count("/") == 1, "invalid_share")
    group, role = map(label, name.split("/"))
    contract = env.get("contracts", {}).get(group)
    require(isinstance(contract, dict) and role in contract.get("roles", {}),
            "unknown_share", share=name)
    rule = contract["roles"][role]
    keys = rule.get("same")
    require(isinstance(keys, list) and keys and all(label(k) for k in keys),
            "invalid_share_contract", share=name)
    return group, contract, rule


def preferences(db, env, dep, deps, opts):
    slot = env.get("slots", {}).get(dep["name"], {})
    group = label(slot.get("sharing_group", "default"))
    fixed = env.get("shared_bindings", {}).get(group, {})
    requests = {}
    for key, need in deps.items():
        if "share" not in need:
            continue
        name = need["share"]
        family, contract, rule = _role(env, name)
        require(rule["capability"] in need.get("capabilities", [])
                and need.get("allocate", False) == rule.get("allocate", False)
                and need["kind"] in ("resource", "deployment"),
                "incompatible_share", dependency=key, share=name)
        scope = [dep["environment"], group, name]
        index = digest(scope)
        prior = db.get("shared_binding", index, False)
        ref = fixed.get(name)
        if prior:
            require(ref in (None, prior["ref"]) and digest(contract) == prior["contract"],
                    "shared_binding_conflict", dependency=key, share=name)
            ref = prior["ref"]
        if ref:
            default = "shared" if need.get("allocate") or need["kind"] == "deployment" else "external"
            choice = opts.get(key, {})
            require(isinstance(choice, dict) and choice.get("ref", ref) == ref,
                    "shared_binding_conflict", dependency=key, share=name)
            opts[key] = dict(choice, ref=ref, mode=choice.get("mode", default))
        requests[key] = (scope, contract, rule, prior)
    return requests


def _ready(db, env, members, grant, scope, contract):
    """A consumer may omit a required role only when its pinned provider is live."""
    from manager.resources import _offers, _authorized, _health
    environment, group, name = scope
    pin = db.get("shared_binding", digest(scope), False)
    if not pin or pin["scope"] != scope or pin["contract"] != digest(contract):
        return False
    ref = pin["ref"]
    if env.get("shared_bindings", {}).get(group, {}).get(name, ref) != ref:
        return False
    _, _, rule = _role(env, name)
    owner = None
    if rule.get("allocate"):
        match = next(((d, p) for r, _, d, p in _offers(db, env, members, environment) if r == ref), None)
        if not match or not _authorized(grant, ref, match[0]):
            return False
        owner, provider = match
    elif ref in members:
        owner = members[ref]
        provider = env["slots"].get(owner["name"], {})
    else:
        provider = env.get("resources", {}).get(ref, {})
        if not grant.has("resources", ref):
            return False
        if provider.get("deployment"):
            owner = members.get(provider["deployment"])
            if not owner:
                return False
        elif provider.get("health") != "healthy":
            return False
    if owner and (owner["environment"] != environment or not grant.sees(owner)
                  or owner.get("taken_over") or _health(owner) != "healthy"):
        return False
    outputs = dict(provider.get("outputs", {}))
    if ref in members:
        outputs["deployment_id"] = ref
    return (rule["capability"] in provider.get("capabilities", []) and not provider.get("taken_over")
            and pin["output"] == digest({k: outputs.get(k) for k in rule["same"]}))


def verify(db, env, members, grant, selected, requests):
    """Only compare trusted output IDs. No credential or value goes into a preview."""
    planned = {}
    for key, (scope, contract, rule, prior) in requests.items():
        environment, group, name = scope
        choice = selected[key]
        ref = choice["ref"]
        if "allocation" in choice:
            owner = members[choice["provider"]]
            from manager.resources import resource_ref
            offers = env["slots"][owner["name"]]["provides"]
            provider = next(v for k, v in offers.items()
                            if resource_ref(db, environment, choice["provider"], k) == ref)
        elif choice["mode"] == "shared":
            provider = env["slots"][members[ref]["name"]]
        else:
            provider = env["resources"][ref]
        outputs = dict(provider.get("outputs", {}))
        if ref in members and choice["mode"] == "shared":
            outputs["deployment_id"] = ref
        names = rule["same"]
        missing = [k for k in names if type(outputs.get(k)) not in (str, int)
                   or not str(outputs[k]).strip()]
        if missing:
            raise Refusal("share_outputs_required", dependency=key, share=name, missing=missing)
        record = dict(ref=ref, scope=scope, contract=digest(contract),
                      output=digest({k: outputs[k] for k in names}))
        require(prior in (None, record) and planned.setdefault(name, record) == record,
                "shared_binding_conflict", dependency=key, share=name)
        choice.update(share=name, sharing_group=group, contract=record["contract"],
                      output=record["output"])
    for scope, contract, _, _ in requests.values():
        environment, group, name = scope
        family = name.split("/")[0]
        for role in contract.get("required", []):
            peer = family + "/" + label(role)
            if peer not in planned:
                require(_ready(db, env, members, grant, [environment, group, peer], contract),
                        "shared_role_required", share=peer)
    return selected


def reserve(db, plan):
    """Called in the same transaction as operation acceptance, after plan recheck."""
    if plan["action"] not in ("deploy", "publish", "rollback"):
        return
    dep = plan["bound"]["deployed"]
    for binding in dep["bindings"].values():
        if "share" not in binding:
            continue
        scope = [dep["environment"], binding["sharing_group"], binding["share"]]
        index = digest(scope)
        record = dict(scope=scope, **{k: binding[k] for k in ("ref", "output", "contract")})
        existing = db.get("shared_binding", index, False)
        require(existing in (None, record), "shared_binding_conflict")
        if not existing:
            db.put("shared_binding", index, record)
