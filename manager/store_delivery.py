"""Registry delivery for approved store installs, independent of device installation.

Only read inventory and recipe descriptions during store preview. Both Registry
previews create private files, so the first child plan is made after confirmation.
"""
from manager import distribution, interaction, package_versions, registry_build
from manager.state import Grant
from providers.github import canonical
from sdk.contract import Refusal, digest, label, require


HINTS = {
    **registry_build.HINT,
    "store_registry_required": "请为此包接入唯一获准的 Registry，或在软件源中指定 registry。",
    "store_registry_unverified": "Registry 推荐包的来源、平台或制品证据不完整，请核对已发布版本。",
}


def _scope(db, actor, step):
    site = db.site()
    grant = Grant(site, actor)
    grant.check("distribution_read", {})
    package = step["package_kind"] + "/" + step["application"]
    choices = [(rid, cfg) for rid, cfg in distribution.scope(site, grant).items()
               if package in cfg["packages"] and step.get("registry", rid) == rid]
    require(len(choices) == 1, "store_registry_required")
    (rid, cfg), = choices
    if "_delivery" in step:
        require(step["_delivery"]["policy"] == digest(cfg), "stale_plan")
    return grant, rid, cfg


def _recommended(db, cfg, step):
    """Use the Release validator without populating or refreshing the index."""
    rid = step["registry"]
    package = step["package_kind"] + "/" + step["application"]
    data = distribution.remote(cfg, "versions", packages=[package])
    try:
        rows = [r for r in data["items"] if distribution.identity(r) == package]
        current = [r for r in rows if r.get("recommended")]
        if not current:
            return None
        require(all(distribution.permitted(cfg, r) for r in current), "denied")
        ids = {package_versions.release_id(rid, r) for r in current}
        require(len(ids) == 1, "store_registry_unverified")
        release, = ids
        records = [r for r in rows if package_versions.release_id(rid, r) == release]
        group = package_versions._versions(rid, records)[release]
        package_versions._merge(db.get(package_versions.INDEX, release, False), group)
        require(group["state"] == "ready" and group["recommended"]
                and not any(a["withdrawn"] for a in group["artifacts"]), "store_registry_unverified")
        require(group["repository"] and canonical(group["repository"]).lower() == step["repository"].lower(),
                "source_binding_conflict")
        artifacts = [dict(platform=a["platform"], arch=a["arch"], sha256=a["sha256"], size_bytes=a["size"])
                     for a in group["artifacts"]]
    except (KeyError, TypeError, AttributeError, ValueError):
        raise Refusal("store_registry_unverified") from None
    result = dict(release_id=release, revision=group["commit"], publisher=group["publisher"],
                  distribution_version=group["revision"], artifacts=artifacts)
    if len(artifacts) == 1:
        result["sha256"] = artifacts[0]["sha256"]
    return result


def _option(db, actor, step, query):
    result = interaction.interact(db, actor, "options", query)
    items = result["items"]
    if not items:
        if result.get("errors"):
            raise Refusal(result["errors"][0]["code"])
        return None
    require(len(items) == 1 and not result.get("cursor"), "store_registry_required")
    item, = items
    require(item.get("repository") and canonical(item["repository"]).lower() == step["repository"].lower(),
            "source_binding_conflict")
    return item


def plan(db, actor, entry, step):
    source = entry["source"]
    require(source["package_kind"] in ("app", "bundle"), "invalid_catalog")
    step.update(application=label(source.get("application", entry["id"])), package_kind=source["package_kind"],
                repository=canonical(source["repository"]))
    if "registry" in source:
        step["registry"] = label(source["registry"])
    grant, rid, cfg = _scope(db, actor, step)
    step.update(registry=rid, _delivery=dict(policy=digest(cfg), pending=[]))
    current = _recommended(db, cfg, step)
    if current:
        step.update(current, state="reuse", delivery_action="reuse")
        return

    grant.approved("distribute", {})
    query = dict(intent="distribute", target="registry", registry=rid,
                 application=step["application"], package_kind=step["package_kind"])
    item = _option(db, actor, step, query)
    if item:
        step.update(release_id=item["release_id"], distribution_version=item["version"],
                    revision=item["commit"], dependents=item.get("dependents", []))
    else:
        query["intent"] = "build"
        item = _option(db, actor, step, query)
        require(item, "build_unavailable")
        step["packages"] = item["packages"]
    step.update(state="install", delivery_action=query["intent"], publisher=item["publisher"],
                platforms=item["platforms"])
    step["_delivery"]["pending"].append(dict(query=query, ref=item["ref"]))


def _preview(db, actor, step, task):
    query = task["query"]
    ref = task.get("ref")
    if not ref:
        # The build receipt pins the exact member Release, even if another
        # candidate became the newest while this store operation was running.
        item = _option(db, actor, step, query)
        require(item, "stale_option")
        ref = item["ref"]
    plan = interaction.interact(db, actor, "preview", dict(ref=ref))
    require(plan.get("state") == "ready" and plan.get("approval") == "approved", "approval_required")
    require(plan["intent"] == query["intent"] and plan["registry"] == query["registry"]
            and plan["kind"] == query["package_kind"] and plan["application"] == query["application"]
            and plan["publisher"] == step["publisher"]
            and canonical(plan["repository"]).lower() == step["repository"].lower(), "stale_plan")
    if "artifacts" in task:
        direct = [r for r in plan["items"] if distribution.identity(r) == distribution.identity(plan)]
        require(plan["release_id"] == query["release_id"]
                and sorted((r["platform"], r["sha256"]) for r in direct)
                == sorted((r["platform"], r["sha256"]) for r in task["artifacts"]), "receipt_mismatch")
    return plan["plan_ref"]


def _child(db, actor, step, key, task, cfg):
    # Store the plan reference BEFORE apply. A lost response, including a crash
    # before the parent checkpoint, must only poll or replay that same operation.
    child_key = digest([key, task["query"]])
    child = db.get("store_child", child_key, False)
    if not child:
        # Other members of the suite can take time to deploy. Do not publish
        # over a recommendation which appeared since the store preview.
        if task["query"]["intent"] == "build":
            require(not _recommended(db, cfg, step), "stale_option")
        ref = _preview(db, actor, step, task)
        with db.atomic():
            child = db.get("store_child", child_key, False)
            if not child:
                db.put("store_child", child_key, dict(actor=actor, plan_ref=ref, request=digest(task)))
    if child:
        require(child["actor"] == actor and child["request"] == digest(task), "request_conflict")
        ref = child["plan_ref"]
        try:
            return interaction.interact(db, actor, "get_operation", dict(plan_ref=ref))
        except Refusal as exc:
            if exc.code != "not_accepted":
                raise
    return interaction.interact(db, actor, "apply", dict(plan_ref=ref, confirm=True))


def _advance(db, actor, step, key):
    grant, _, cfg = _scope(db, actor, step)
    grant.approved("distribute", {})
    pending = step["_delivery"]["pending"]
    if pending:
        task = pending[0]
        step["delivery_stage"] = task["query"]["intent"]
        op = _child(db, actor, step, key, task, cfg)
        step["operation_id"] = op["operation_id"]
        if op["status"] in ("queued", "running"):
            return
        require(op["status"] != "unknown", "outcome_unknown")
        require(op["status"] == "succeeded", op.get("code", "store_publish_failed"))
        pending.pop(0)
        if op["action"] == "build":
            step.update(release_id=package_versions.release_id(step["registry"], op),
                        distribution_version=op["version"], revision=op["commit"])
            # Registry build emits members before the Bundle. Do not publish
            # unrelated candidates from the same repository or registry.
            for query in op["distribution_options"]:
                artifacts = [r for r in op["items"] if r["kind"] == query["package_kind"]
                             and r["application"] == query["application"]]
                pending.append(dict(query=query, artifacts=artifacts))
        if pending:
            return
    step["delivery_stage"] = "verify"
    current = _recommended(db, cfg, step)
    require(current and current["release_id"] == step["release_id"], "store_verification_failed")
    step.update(current, state="succeeded")


def advance(db, actor, step, key):
    step["state"] = "running"
    try:
        _advance(db, actor, step, key)
    except Refusal as exc:
        if exc.code != "distribution_unavailable":
            raise
        # The publisher may have accepted the work. Reopen the durable child.
        attempts = step["_delivery"].get("retries", 0) + 1
        step["_delivery"]["retries"] = attempts
        require(attempts <= 3, "outcome_unknown")
    else:
        step["_delivery"].pop("retries", None)


def verify(db, actor, step):
    _, _, cfg = _scope(db, actor, step)
    current = _recommended(db, cfg, step)
    require(current and all(value == step.get(k) for k, value in current.items()), "store_verification_failed")
