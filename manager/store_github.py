"""Plan store entries using the normal GitHub intake and site replica pool.

Selection is by repository and manifest. Preview caches immutable sources only,
and reserves capacity in memory across the items of this one suite. Execution
must still acquire the approved location and revalidate the actual publication.
"""
from manager import intake
from manager.plan import deployment_ref
from manager.state import now
from providers.github import canonical
from sdk.contract import digest, new, require


def _registered(catalog, data, repo, manifest, source, key):
    matches = []
    for app, item in data["projects"].items():
        if (item["source"] not in catalog.sources or app not in catalog.apps
                or source and source != item["source"]
                or not manifest and not source and item.get("store_key") != key):
            continue
        model = catalog.apps[app]
        if (model["source"] == item["source"] and item["repository"].casefold() == repo.casefold()
                and (not manifest or model["manifest"] == manifest)):
            matches.append((model, item))
    require(len(matches) <= 1, "select_source_or_slot")
    require(not source or matches, "source_binding_conflict")
    return matches[0] if matches else None


def _acquire(db, site, data, actor, target, version, index):
    """A fresh store installation may never mutate a live deployment."""
    require(not any(d["state"] != "removed" and d["environment"] == target["environment"]
                    and d["project"] == target["project"] for d in db.all("deployment").values()),
            "deployment_review_required")
    expanded, record, publication, updating = intake._allocate(
        db, site, data, actor, target, version, slot_index=index)
    require(not updating, "deployment_review_required")
    # The normal fingerprint includes every other deployment and the full
    # materialized site. Those change after each sibling in a suite. Pin the
    # specific operation (including all bindings and source digests) instead.
    effect = {k: v for k, v in publication["effect"].items()
              if k not in ("fingerprint", "dependency_choices", "state_choices")}
    witness = digest([record, effect, publication["args"], publication["bound"],
                      data["slots"][publication["deployment"]]])
    return expanded, record, publication, witness


def _plan(catalog, site, data, target, version, policy, step, context):
    from manager.store_install import _public_assembly

    db, actor = catalog.db, catalog.grant.actor
    env, app = target["environment"], target["project"]
    projects = context.setdefault("projects", set())
    require(app not in projects, "store_binding_conflict")
    host, pool = intake._authorize(site, data, actor, target)
    reserved = context.setdefault("reserved", set())
    slots = data["slots"]
    slot = "git-" + app
    ref = deployment_ref(env, slot)
    step.update(application=app, slot=slot, source="github-" + app, revision=version["revision"])
    if step.get("placement", {}).get("strategy") == "new":
        require(ref not in slots and not db.get("deployment", ref, False), "store_new_slot_required")
    if ref in slots:
        index = slots[ref]["index"]
    else:
        capacity = data["environments"].get(env, {}).get("capacity", len(pool["slots"]))
        used = sum(s["environment"] == env for s in slots.values())
        require(used + sum(h == host for h, _ in reserved) < capacity, "pool_full")
        taken = {s["index"] for s in slots.values() if s["host"] == host}
        index = next((i for i in range(len(pool["slots"]))
                      if i not in taken and (host, i) not in reserved), None)
        require(index is not None, "pool_full")
    _, _, publication, witness = _acquire(db, site, data, actor, target, version, index)
    step.update(state="install", deployment=ref,
                assembly=_public_assembly(publication["effect"]["assembly"]),
                _github=dict(target=target, version=version, policy=policy, index=index, witness=witness,
                             bindings=publication["effect"].get("bindings", {})))
    projects.add(app)
    reserved.add((host, index))


def plan(catalog, environment, entry, step, context, *, selection=None):
    """Resolve an existing registration first. Only new projects need a network read."""
    db, actor = catalog.db, catalog.grant.actor
    repo = canonical(entry["source"]["repository"])
    manifest = entry["source"].get("manifest")
    target = dict(environment=environment, repository=repo)
    if not manifest and entry.get("key"):
        target["store_key"] = entry["key"]
    step["repository"] = repo
    with db.atomic():
        site, data = db.before_intake(), intake._catalog(db)
        host = data["environments"].get(environment, {}).get("host", environment)
        require(host in site.get("github", {}), "store_github_pool_required")
        _, pool = intake._authorize(site, data, actor, target)
        policy = digest(site)
        existing = _registered(catalog, data, repo, manifest, step.get("source"), entry.get("key"))
        if existing:
            require(not selection, "stale_option")
            model, src = existing
            target.update(project=model["project"], **intake.settings(src))
            revision = src.get("revision", src["commit"])
            row = src["revisions"][revision]
            origin = row.get("origin") or dict(kind="github", repository=repo,
                                               commit=src["commit"], verified=True)
            version = dict(kind=src["kind"], port=src["port"], manifest=model["manifest"],
                           digest=row["digest"], commit=origin["commit"], revision=revision,
                           origin=origin, expected_source=digest(src), discovery=row.get("discovery"))
            _plan(catalog, site, data, target, version, policy, step, context)
            step["hint"] = f"复用已登记的 {repo}，在 {environment} 分配运行位置并内部发布。"
            return

    def select(commit, candidates):
        if manifest:
            require(not selection, "stale_option")
            exact = [r for r in candidates if r["manifest"] == manifest and not r["inferred"]]
            require(len(exact) == 1, "store_manifest_mismatch")
            return exact[0]["application"]
        if len(candidates) == 1:
            require(not selection, "stale_option")
            return candidates[0]["application"]
        scope = (str(db.site_id), actor, environment, entry.get("key"), repo, commit)
        choices = {"manifest-" + digest([scope, r["application"], r["manifest"]])[:28]: r
                   for r in candidates}
        step["candidates"] = [dict(ref=k, name=r["application"] + " · " + r["manifest"])
                              for k, r in choices.items()]
        if not selection:
            step["hint"] = "仓库包含多个应用，请选择本次要部署的应用清单。"
        require(selection, "application_selection_required")
        require(selection in choices, "stale_option")
        step["selected"] = selection
        return choices[selection]["application"]

    require(not db.in_transaction, "transaction_conflict")
    target.update(project=intake._project_id(repo), **intake.settings({}))
    with intake._snapshot(db, actor, target, None, pool, policy, select=select) as parts:
        site, data, version = parts
        # A bare static site has no discovered application, only an inferred file.
        require(not manifest or version.get("discovery"), "store_manifest_mismatch")
        require(not selection or step.get("selected"), "stale_option")
        require(target["project"] not in data["projects"], "project_conflict")
        version["expected_source"] = digest(None)
        _plan(catalog, site, data, target, version, policy, step, context)
        step["hint"] = (f"从 {repo} 接入 {version['manifest']}，固定提交 {version['commit'][:12]}，"
                        f"在 {environment} 分配运行位置并内部发布。")


def submit(db, actor, environment, step, key):
    """Invoked under the same transaction as the parent's store_child checkpoint."""
    require(db.in_transaction, "transaction_required")
    saved = step["_github"]
    target = saved["target"]
    require(target["environment"] == environment and target["project"] == step["application"],
            "request_conflict")
    site, data = db.before_intake(), intake._catalog(db)
    require(digest(site) == saved["policy"], "stale_plan")
    if step.get("placement", {}).get("strategy") == "new":
        require(step["deployment"] not in data["slots"] and not db.get("deployment", step["deployment"], False),
                "store_new_slot_required")
    require(not db.pending(), "busy")
    expanded, record, publication, witness = _acquire(
        db, site, data, actor, target, saved["version"], saved["index"])
    require(witness == saved["witness"], "stale_plan")
    op = intake._accept(db, actor, data, expanded, record, publication, new("git"), now() + 300000)
    return op["operation_id"]
