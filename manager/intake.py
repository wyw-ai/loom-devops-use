"""Operator-managed GitHub projects, logical environments and site-owned replica pools.

An intake plan never runs a repository command. Registration pins a source
without reserving capacity. A combined connection can also submit a publish
in the same site journal transaction.
"""
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from manager.ingress import domain, matches
from manager.plan import deployment_ref, proposal
from manager.state import Grant, now
from sdk.contract import Refusal, check, digest, fields, label, new, require

ACTIONS = ("preview_github", "publish_github", "configure_environment")
BUILD_FIELDS = ("build_provider", "branch", "workflow", "artifact")
BUILD_HINT = ("登记前用 inspect(query=仓库地址) 查重，省略 view。公开源码可直接读取。同仓可登记多个应用，首轮省略 application 和 port。多解时从 candidates 选择 application。"
              "私仓按完整 HTTPS 地址自动匹配个人或组织授权，无需选择账号。未覆盖时在「设置 → GitHub App 绑定」核对。"
              "branch 默认 HEAD。build_provider 默认 devops，选择 github_actions 时须填写 workflow"
              "（如 build.yml）和 artifact（精确产物名）。只读取对应提交的成功构建。")


def settings(source):
    """Old catalog entries represent the default branch and a local build."""
    return dict({"build_provider": "devops", "branch": "HEAD"},
                **{k: source[k] for k in BUILD_FIELDS if k in source})


def _settings(changes, current=None):
    from providers import github

    selected = settings(current or {})
    if changes.get("build_provider") == "devops":
        selected.pop("workflow", None)
        selected.pop("artifact", None)
    for k in BUILD_FIELDS:
        if k in changes:
            require(isinstance(changes[k], str) and changes[k], "invalid_fields")
            selected[k] = changes[k]
    github.validate_options(**selected)
    return selected


def _placement(discovery=None):
    """Stable identity of a running GitHub slot, independent of the current ref."""
    discovery = discovery or {}
    return {
        "unit": discovery.get("unit") or "web",
        "units": sorted(discovery.get("units", ["web"])),
        "services": sorted(discovery.get("services", [])),
        "endpoints": sorted(discovery.get("endpoints", ["web"])),
        "protocol": discovery.get("protocol", "http"),
    }


def _pin(db, source, version, *, slots=None):
    """Keep the original evidence and cache path for every published revision."""
    revision = version["revision"]
    row = dict(path=str(db.path / "github" / version["digest"]), digest=version["digest"])
    discovery = version.get("discovery")
    if source.get("managed_service"):
        from manager.compose_promotion import check_recipe
        check_recipe(version, source["managed_service"])
    if discovery:
        require(discovery["application"] == source["project"]
                and discovery["manifest"] == version["manifest"], "source_changed")
        row["discovery"] = discovery
    # A refresh, provider switch or direct publish can all move the source ref.
    # Never let any of them silently change the placement of an active release.
    if slots is None:
        slots = _catalog(db)["slots"]
    placement = _placement(discovery)
    require(all((s.get("placement") or _placement()) == placement for s in slots.values()
                if s["project"] == source["project"]), "topology_change_requires_handoff")
    previous = source["revisions"].get(revision)
    if previous:
        require(all(previous.get(k) == v for k, v in row.items()), "source_changed")
        # A different transport can have a different archive hash for the same
        # tree. Preview the canonical evidence that resolve() will actually use.
        version["origin"] = previous.get("origin") or dict(
            kind="github", label=source["repository"], repository=source["repository"],
            commit=version["commit"], verified=True)
    else:
        source["revisions"][revision] = dict(row, origin=version["origin"])
    source.update(commit=version["commit"], revision=revision)


def _id(value):
    require(isinstance(value, str) and re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?", value
    ), "bad_reference")
    return value


def _catalog(db):
    return db.get("catalog", "github", False) or dict(environments={}, projects={}, slots={})


def _enabled(grant, host):
    return grant.local or (host in grant.data.get("github_hosts", [])
                           and grant.has("environments", host))


def _manage(grant):
    return grant.local or grant.data.get("manage_environments") is True


def _allow(grant, key, item):
    values = grant.data.setdefault(key, [])
    if not grant.has(key, item):
        values.append(item)


def _project_id(repository):
    name = re.sub("[^a-z0-9-]+", "-", repository.rsplit("/", 1)[1].lower())
    return _id(name.strip("-")[:48].rstrip("-"))


def _matches(pattern, host):
    # A delegated label suffix can keep tenants on the same wildcard DNS
    # record separate. Expand only the specific approved host into ingress.
    if pattern.startswith("*-"):
        suffix = domain("x" + pattern[1:])[1:]
        return host.endswith(suffix) and "." not in host[:-len(suffix)]
    return matches(domain(pattern), host)


def materialize(site, data):
    """Project one consistent PG catalog snapshot onto a fresh site document."""
    pools = site["github"]
    envs = site["environments"]
    operators = [Grant(site, actor) for actor in site.get("grants", {})]
    for name, record in sorted(data["environments"].items()):
        base = record["host"]
        require(base in pools and base in envs, "environment_offline")
        if name != base:
            require(name not in envs, "environment_conflict")
            template = envs[base]
            envs[name] = dict(slots={}, ingress=dict(
                allowed_edges=template.get("ingress", {}).get("allowed_edges", []), projects={}),
                offline=template.get("offline", False),
                taken_over=template.get("taken_over", False))
            # Logical environments share the host's replica pool and executor.
            for binding in ("executor", "executors"):
                if binding in template:
                    envs[name][binding] = template[binding]
            for edge in site.get("network", {}).get("edges", {}).values():
                if base in edge.get("tunnels", {}):
                    edge["tunnels"][name] = edge["tunnels"][base]
            for grant in operators:
                if _enabled(grant, base):
                    _allow(grant, "environments", name)
        envs[name]["purpose"] = record["purpose"]
    for project, source in sorted(data["projects"].items()):
        base = source["host"]
        key = source["source"]
        require(base in pools and key not in site["sources"], "project_conflict")
        options = settings(source)
        ref = "默认分支" if options["branch"] == "HEAD" else options["branch"]
        site["sources"][key] = dict(project=project, current=source.get("revision", source["commit"]),
                                    github=True, upstream=dict(kind="github", repository=source["repository"],
                                                               label=source["repository"], ref=ref, **options),
                                    revisions=source["revisions"])
        if source.get("store_key"):
            site["sources"][key]["store_key"] = source["store_key"]
        if source.get("base_image"):
            site["sources"][key]["base_image"] = source["base_image"]
        for grant in operators:
            # A host handoff must not broaden visibility of an existing service.
            if source.get("managed_service") and not (
                    grant.has("projects", project) and grant.has("sources", source["previous_source"])):
                continue
            if _enabled(grant, base):
                _allow(grant, "projects", project)
                _allow(grant, "sources", key)
    for allocation in sorted(data["slots"].values(), key=lambda r: r["deployment"]):
        name, project = allocation["name"], allocation["project"]
        env = envs[allocation["environment"]]
        base = allocation["host"]
        pool = pools[base]
        node = pool["slots"][allocation["index"]]
        env.setdefault("ingress", {"allowed_edges": [], "projects": {}})
        require(digest(node) == allocation["location"], "replica_slot_changed")
        require(name not in env["slots"] and project not in env["ingress"]["projects"],
                "environment_conflict")
        capacity = node.get("max_replicas", 2)
        require(type(capacity) is int and 1 <= capacity <= 256, "invalid_replicas")
        names = (["blue", "green"] + [f"worker-{n}" for n in range(3, capacity + 1)])[:capacity]
        members = [dict(name=key) for key in names]
        conf = dict(provider="docker", members=members, network=node["network"],
                    container_port=data["projects"][project]["port"], wait=30,
                    internal=True, restricted=True)
        placement = allocation.get("placement") or _placement()
        env["slots"][name] = dict(project=project, units={placement["unit"]: conf},
                                  max_replicas=capacity)
        env["ingress"]["projects"][project] = dict(
            domains=allocation["domains"], endpoints=placement["endpoints"], default_access="public",
            groups=dict(default=names, **{key: [key] for key in names}))
        for grant in operators:
            if _enabled(grant, base):
                _allow(grant, "deployments", allocation["deployment"])
                for host in allocation["domains"]:
                    if any(_matches(pattern, host) for pattern in pool.get("domains", [])):
                        _allow(grant, "domains", host)
    return site


def _expanded(db, site, data):
    """Project a tentative catalog in the same order as Store.site()."""
    expanded = materialize(site, data)
    placements = db.all("store_placement")
    if placements:
        from manager import store_images
        store_images.materialize(expanded, placements)
    return expanded


def _environments(site, data, grant):
    result = {}
    for host, pool in site.get("github", {}).items():
        if not _enabled(grant, host):
            continue
        names = [host] + sorted(n for n, d in data["environments"].items()
                                if d["host"] == host and n != host)
        total = len(pool["slots"])
        for name in names:
            env = site["environments"][name]
            meta = data["environments"].get(name, {})
            result[name] = dict(
                environment=name, base=name == host, host=host, revision=meta.get("revision", 0),
                purpose=env.get("purpose", ""), capacity=meta.get("capacity", total),
                paused=meta.get("paused", False), domains=pool.get("domains", []),
                used=sum(r["environment"] == name for r in data["slots"].values()),
                remaining=total - sum(r["host"] == host for r in data["slots"].values()),
                dockerfile=pool.get("allow_dockerfile") is True,
                offline=bool(env.get("offline") or env.get("taken_over")))
    return result


def choices(db, site, grant):
    if not site.get("github") or not all(grant.has("actions", a) for a in
            ("save_project", "build", "deploy", "publish", "get_operation")):
        return
    data = _catalog(db)
    envs = _environments(site, data, grant)
    if not envs:
        return
    registered = db.all("project")
    projects = [
        dict({k: p[k] for k in ("project", "repository", "commit", "kind", "port", "host")},
             revision=p.get("revision", p["commit"]), **settings(p),
             hosts=[h for h in sorted(site["github"])
                    if not p.get("managed_service") and h in envs and _compatible(site, p, h)])
        for p in data["projects"].values()
        if p["host"] in envs and grant.has("projects", p["project"])
        and not registered.get(p["project"], {}).get("removed")
    ]
    return dict(environments=list(envs.values()), projects=projects, can_manage=_manage(grant))


def configure(db, actor, args):
    fields(args, "environment base purpose capacity paused expected_revision")
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        host, name = label(args["base"]), _id(args["environment"])
        require(_manage(grant) and _enabled(grant, host) and host in site.get("github", {}),
                "denied")
        grant.check("preflight", dict(environment=host))
        data = _catalog(db)
        envs = _environments(site, data, grant)
        current = envs.get(name, {})
        require((name not in site["environments"] or current.get("host") == host),
                "environment_conflict")
        revision = args["expected_revision"]
        require(type(revision) is int and revision == current.get("revision", 0),
                "stale_revision")
        maximum = len(site["github"][host]["slots"])
        capacity = args["capacity"]
        require(type(capacity) is int and 0 < capacity <= maximum
                and capacity >= current.get("used", 0)
                and (name != host or capacity == maximum), "invalid_capacity")
        purpose = args["purpose"]
        require(type(args["paused"]) is bool and isinstance(purpose, str)
                and len(purpose) <= 120 and all(c.isprintable() for c in purpose))
        require(not db.pending(), "busy")
        record = dict(host=host, revision=revision + 1, capacity=capacity,
                      purpose=purpose.strip(), paused=args["paused"])
        data["environments"][name] = record
        db.put("catalog", "github", data)
        db.put("environment_change", new("env"), dict(
            environment=name, actor=actor, at=now(), **record))
        return _environments(db.site(), data, grant)[name]


def _authorize(site, data, actor, key):
    grant = Grant(site, actor)
    name = key["environment"]
    host = data["environments"].get(name, {}).get("host", name)
    require(host in site.get("github", {}) and _enabled(grant, host), "denied")
    for action in ("preflight", "status", "get_operation", "build", "deploy"):
        grant.check(action, dict(environment=host))
    for action in ("save_project", "deploy" if key.get("release_id") else "publish"):
        grant.approved(action, dict(environment=host))
    env = site["environments"][host]
    require(not env.get("offline") and not env.get("taken_over"), "environment_offline")
    require(not data["environments"].get(name, {}).get("paused"), "admissions_paused")
    pool = site["github"][host]
    if key.get("domain"):
        grant.approved("set_ingress", dict(environment=host))
        require(not key["domain"].startswith("*") and any(
            _matches(p, key["domain"]) for p in pool.get("domains", [])), "domain_denied")
    return host, pool


def _compatible(site, source, host):
    pool = site["github"][host]
    if source["kind"] in ("dockerfile", "official"):
        return pool.get("allow_dockerfile") is True
    return site["github"][source["host"]]["static_image"] == pool["static_image"]


def _enroll(db, site, data, actor, host, key, version, *, registration=False):
    """Stage authorization and immutable source metadata independently of placement."""
    project = key["project"]
    source = "github-" + project
    model = db.get("project", project, False)
    record = dict(project=project, source=source, revision=1, manifest=version["manifest"])
    previous = data["projects"].get(project)
    if (previous or {}).get("managed_service"):
        require(registration and "edit" in key and settings(previous) == settings(key),
                "explicit_adoption_required")
    require(version.get("expected_source") == digest(previous), "stale_plan")
    if model and model.get("removed") and previous:
        model = None
    if model:
        require((not registration or "edit" in key) and previous and model["source"] == source
                and model["manifest"] == version["manifest"], "project_conflict")
        record = model  # Display name, description and metadata revision survive publishes.
    if previous:
        require(_enabled(Grant(site, actor), previous["host"]), "denied")
        require(previous["repository"].casefold() == key["repository"].casefold(),
                "project_conflict")
        require(_compatible(site, previous, host), "incompatible_github_pool")
        require(previous["port"] == version["port"], "endpoint_migration_required")
    else:
        require(not any(s["project"] == project for s in site["sources"].values()),
                "project_conflict")
    if "edit" in key:
        require(model and model["revision"] == key["edit"]["expected_revision"], "stale_plan")
        record = dict(model, revision=model["revision"] + 1, **key["edit"]["metadata"])
    if not key.get("release_id"):
        from manager.builds import describe
        record = describe(record, version.get("discovery"))
        entry = dict(
            host=previous["host"] if previous else host, project=project, source=source,
            repository=key["repository"], kind=version["kind"], port=version["port"],
            revisions=previous["revisions"] if previous else {}, **settings(key))
        # A store alias distinguishes inferred apps without a declared manifest.
        # It is never used in place of repository identity.
        if alias := (previous or {}).get("store_key") or key.get("store_key"):
            entry["store_key"] = alias
        if (previous or {}).get("managed_service"):
            entry.update({k: previous[k] for k in ("managed_service", "previous_source", "base_image")
                          if k in previous})
        if previous and previous["kind"] != entry["kind"]:
            require(all(_compatible(site, entry, slot["host"]) for slot in data["slots"].values()
                        if slot["project"] == project), "incompatible_github_pool")
        _pin(db, entry, version, slots=data["slots"])
        data["projects"][project] = entry
    return record


def _allocate(db, site, data, actor, key, version, *, slot_index=None):
    """Apply an allocation to an in-memory catalog, never to site.json."""
    host, pool = _authorize(site, data, actor, key)
    project, env, domain_name = key["project"], key["environment"], key.get("domain")
    record = _enroll(db, site, data, actor, host, key, version)
    pinned = data["projects"][project]["revisions"][version["revision"]]
    discovery = pinned.get("discovery", {})
    require(not discovery.get("build_only"), "build_target_required")
    require(not discovery.get("missing"), "deployment_inputs_required", missing=discovery.get("missing", []))
    name = "git-" + project
    ref = deployment_ref(env, name)
    slots = data["slots"]
    allocation = slots.get(ref)
    if allocation:
        require(slot_index is None or allocation["index"] == slot_index, "stale_plan")
        require((allocation.get("placement") or _placement()) == _placement(discovery),
                "topology_change_requires_handoff")
    else:
        used = {v["index"] for v in slots.values() if v["host"] == host}
        capacity = data["environments"].get(env, {}).get("capacity", len(pool["slots"]))
        require(sum(v["environment"] == env for v in slots.values()) < capacity, "pool_full")
        # Store suites preflight several independent projects against one pool.
        # Never silently relocate a confirmed item when another slot becomes free.
        index = slot_index
        if index is None:
            index = next((i for i in range(len(pool["slots"])) if i not in used), None)
        else:
            require(index not in used and 0 <= index < len(pool["slots"]), "stale_plan")
        require(index is not None, "pool_full")
        location = pool["slots"][index]
        require(not any(
            c.get("network") == location["network"]
            for e in site["environments"].values()
            for slot in e.get("slots", {}).values() for c in slot.get("units", {}).values()
        ), "replica_slot_changed")
        for item in slots.values():
            row = site["github"][item["host"]]["slots"][item["index"]]
            require(row["network"] != location["network"], "replica_slot_changed")
        allocation = slots[ref] = dict(
            environment=env, deployment=ref, name=name, project=project, host=host,
            index=index, location=digest(location), domains=[], placement=_placement(discovery))
    if domain_name:
        require(not any(
            domain_name in rule.get("domains", ())
            for e in site["environments"].values()
            for rule in e.get("ingress", {}).get("projects", {}).values()
        ), "domain_conflict")
        require(all(domain_name not in a["domains"] for r, a in slots.items() if r != ref),
                "domain_conflict")
        if domain_name not in allocation["domains"]:
            allocation["domains"].append(domain_name)
    expanded = _expanded(db, site, data)
    grant = Grant(expanded, actor)
    grant.approved("save_project", record)
    dep = db.get("deployment", ref, False)
    updating = bool(dep and dep["state"] != "removed")
    require(not updating or dep["project"] == project, "project_conflict")
    reuse = key.get("release_id")
    action = "deploy" if reuse else "publish"
    args = dict(release_id=reuse) if reuse else dict(revision=version["revision"])
    if "bindings" in key:
        args["bindings"] = key["bindings"]
    if updating:
        args["deployment"] = ref
    else:
        args.update(project=project, environment=env, name=name)
    if domain_name and (not updating or not any(r["domain"] == domain_name and r["path"] == "/"
                                              and not r.get("deny") for r in dep.get("ingress", []))):
        args["ingress"] = [dict(domain=domain_name)]
    check(action, args, preflight=True)
    plan = proposal(db, expanded, grant, action, args, project_record=record)
    grant.approved(action, plan)
    return expanded, record, plan, updating


def _expire(db, root, data):
    # Never delete a registered revision. Unconfirmed caches are private to
    # the site, addressed by digest, and expire well after any preview.
    retained = {r["digest"] for p in data["projects"].values() for r in p["revisions"].values()}
    for item in root.iterdir():
        if (item.name not in retained and re.fullmatch("[a-f0-9]{64}", item.name)
                and item.is_dir() and not item.is_symlink()
                and item.stat().st_mtime < time.time() - 3600):
            shutil.rmtree(item)


@contextmanager
def _snapshot(db, actor, target, port, pool, policy_hash, *, implicit=False, select=None):
    from providers import github, github_managed

    if port is not None:
        require(type(port) is int and 0 < port <= 65535, "invalid_port")
    cache = db.path / "github"
    cache.mkdir(mode=0o700, exist_ok=True)
    # No database transaction or writer lock during remote I/O.
    with tempfile.TemporaryDirectory(dir=cache) as folder:
        root = Path(folder) / "source"
        options = settings(target)
        provenance = {}
        commit = github.fetch(target["repository"], root, actor=actor,
                              scope=github_managed.read_scope(db, db.base_site(), actor),
                              provenance=provenance, **options)
        version = github.prepare(root, target["project"], port=port,
                                 implicit=implicit, select=partial(select, commit) if select else None,
                                 repository=target["repository"], provenance=provenance,
                                 static_image=pool["static_image"],
                                 allow_dockerfile=pool.get("allow_dockerfile", False))
        if version.get("discovery"):
            target["project"] = _id(version["discovery"]["application"])
        origin = dict(kind="github", repository=target["repository"], commit=commit,
                      verified=True, ref="默认分支" if options["branch"] == "HEAD" else options["branch"],
                      **options, **{k: provenance[k] for k in
                                    ("private", "run_id", "sha256", "authorization") if k in provenance})
        # One commit can yield different outputs for different workflows and reruns.
        # Preserve 40-character revision IDs for existing default-branch imports.
        revision = commit
        if options["build_provider"] == "github_actions" or options["branch"] != "HEAD":
            artifact = origin.get("sha256") if options["build_provider"] == "github_actions" else None
            revision += "-" + digest([options, origin.get("run_id"), artifact, version["digest"]])[:24]
        version.update(commit=commit, revision=revision, origin=origin)
        with db.atomic():
            site = db.before_intake()
            require(policy_hash == digest(site), "stale_plan")
            data = _catalog(db)
            _expire(db, cache, data)
            dest = cache / version["digest"]
            if not dest.exists():
                root.rename(dest)
            require(dest.is_dir() and not dest.is_symlink(), "source_changed")
            os.utime(dest, None)
            yield site, data, version


def _registration_pool(site, actor, existing_host=None):
    """Select a source policy, not a runtime slot. Offline or full pools can register."""
    grant = Grant(site, actor)
    hosts = [h for h in site.get("github", {}) if _enabled(grant, h)]
    require(hosts, "denied")
    selected = existing_host or site.get("github_registration", {}).get("host")
    if selected is None:
        require(len(hosts) == 1, "github_source_policy_required")
        selected = hosts[0]
    require(selected in hosts, "denied")
    grant.approved("save_project", {})
    for a in ("preflight", "get_operation", "status"):
        grant.check(a, {})
    return selected


def _registration(db, site, data, actor, target, version):
    from providers.runtime import resolve

    host = _registration_pool(site, actor, target.get("edit", {}).get("host"))
    record = _enroll(db, site, data, actor, host, target, version, registration=True)
    expanded = _expanded(db, site, data)
    grant = Grant(expanded, actor)
    grant.approved("save_project", record)
    require(grant.has("sources", record["source"]), "source_denied")
    resolve(expanded, record, version["revision"])
    return record


def preview_registration(db, actor, changes, *, edit=None):
    from providers import github

    with db.atomic():
        base = db.before_intake()
        data = _catalog(db)
        if edit:
            app = edit["application"]
            previous = data["projects"].get(app)
            require(previous and edit["source_stamp"] == digest(previous), "stale_option")
            host = _registration_pool(base, actor, previous["host"])
            repo, port = previous["repository"], previous["port"]
            target = dict(repository=repo, project=app, edit=dict(host=host,
                          expected_revision=edit["revision"], metadata=edit["metadata"]),
                          **_settings(changes, previous))
        else:
            fields(changes, "repository", "application port " + " ".join(BUILD_FIELDS))
            repo = github.canonical(changes["repository"])
            app = _id(changes["application"]) if "application" in changes else _project_id(repo)
            previous = data["projects"].get(app)
            host = _registration_pool(base, actor)
            port = changes.get("port")
            target = dict(repository=repo, project=app, **_settings(changes))
        expected = digest(previous)
        policy_hash = digest(base)
    with _snapshot(db, actor, target, port, base["github"][host], policy_hash,
                   implicit=not edit and "application" not in changes) as parts:
        site, data, version = parts
        if app != target["project"]:
            app = target["project"]
            require(app not in data["projects"], "project_conflict")
            expected = digest(None)
        version["expected_source"] = expected
        record = _registration(db, site, data, actor, target, version)
        ref, expires = new("reg"), now() + 300000
        db.put("github_preview", ref, dict(actor=actor, target=target, version=version,
                                          expires_at=expires, policy_hash=policy_hash))
        return dict(plan_ref=ref, expires_at=expires, expires_in_seconds=300,
                    state="ready", approval="approved", next="apply", intent="app_edit" if edit else "github_register",
                    application=app, source=record["source"], repository=repo, kind=version["kind"],
                    commit=version["commit"], revision=version["revision"], candidate_origin=version["origin"],
                    port=version["port"], deployed=False, discovery=version.get("discovery"), **settings(target))


def register(db, actor, args):
    """Publish the registration and completed operation in the same transaction."""
    from manager.api import operation

    check("save_project", args)
    ref = args["plan_ref"]
    require(ref.startswith("reg-"), "invalid_plan")
    with db.atomic():
        saved = db.get("github_preview", ref)
        require(saved["actor"] == actor, "denied")
        grant = Grant(db.site(), actor)
        grant.check("get_operation", {})
        if db.get("plan", ref, False):
            return operation(db, grant, dict(plan_ref=ref))
        require(saved["expires_at"] >= now(), "plan_expired")
        site, data = db.before_intake(), _catalog(db)
        require(saved["policy_hash"] == digest(site), "stale_plan")
        require(not db.pending(), "busy")
        record = _registration(db, site, data, actor, saved["target"], saved["version"])
        project = record["project"]
        db.put("catalog", "github", data)
        db.put("project", project, record)
        target = saved["target"]
        op = dict(operation_id=new("op"), plan_ref=ref, actor=actor,
                  action="app_edit" if "edit" in target else "github_register",
                  project=project, source=record["source"], commit=saved["version"]["commit"],
                  revision=saved["version"]["revision"], **settings(target),
                  status="succeeded", steps=[], created=now(), finished=now(), deployed=False)
        db.put("plan", ref, dict(op, args={}, bound={}, expires_at=saved["expires_at"]))
        db.put("operation", op["operation_id"], op)
        return op


def _preview(db, site, data, actor, target, version, policy_hash):
    _, _, plan, updating = _allocate(db, site, data, actor, target, version)
    plan_ref, expires = new("git"), now() + 300000
    db.put("github_preview", plan_ref, dict(
        actor=actor, target=target, version=version, expires_at=expires,
        fingerprint=plan["effect"]["fingerprint"], policy_hash=policy_hash))
    return dict(**target, plan_ref=plan_ref, expires_at=expires, expires_in_seconds=300,
                deployment=plan["deployment"], name=plan["bound"]["deployed"]["name"],
                commit=version["commit"], revision=version["revision"], candidate_origin=version["origin"],
                kind=version["kind"], port=version["port"],
                updating=updating, entry_routes=plan["effect"].get("entry_routes", []),
                assembly=plan["effect"].get("assembly", []), discovery=version.get("discovery"),
                dependency_choices=plan["effect"].get("dependency_choices", []),
                added_lines=plan["effect"].get("added_lines", []))


def preview(db, actor, args, *, expected_revision=None):
    """Connect a remote source, launch a pinned snapshot, or promote an existing Release."""
    from providers import github

    fields(args, "environment", "repository project port domain release_id bindings " + " ".join(BUILD_FIELDS))
    target = dict(environment=label(args["environment"]))
    if "bindings" in args:
        require(type(args["bindings"]) is dict)
        target["bindings"] = args["bindings"]
    if "domain" in args:
        target["domain"] = domain(args["domain"])
    if "project" in args:
        target["project"] = _id(args["project"])
    if "repository" in args:
        require("release_id" not in args, "invalid_fields")
        target["repository"] = github.canonical(args["repository"])
        if "project" not in target:
            target["project"] = _project_id(target["repository"])
    else:
        require("project" in target and "port" not in args and not set(BUILD_FIELDS).intersection(args),
                "invalid_fields")
    if "release_id" in args:
        target["release_id"] = label(args["release_id"])
    with db.atomic():
        base, data = db.before_intake(), _catalog(db)
        _, pool = _authorize(base, data, actor, target)
        policy_hash = digest(base)
        app = target["project"]
        source = data["projects"].get(app)
        expected = digest(source)
        if "repository" not in target:
            grant = Grant(db.site(), actor)
            require(source and grant.has("projects", app) and grant.has("sources", source["source"]),
                    "not_found")
            record = db.get("project", app)
            require(not record.get("removed"), "not_found")
            revision = source.get("revision", source["commit"])
            if "release_id" in target:
                release = db.get("release", target["release_id"])
                require(release["project"] == app and release["source"] == source["source"]
                        and grant.sees(release) and (release.get("actor") in (None, actor)
                        or grant.has("audit", "others")), "bad_release")
                revision = release["revision"]
            require(revision in source["revisions"], "unknown_revision")
            require(expected_revision in (None, revision), "stale_option")
            row = source["revisions"][revision]
            origin = row.get("origin") or dict(kind="github", repository=source["repository"],
                                                commit=revision, verified=True)
            target.update(repository=source["repository"], **settings(origin if "release_id" in target else source))
            version = dict(kind=source["kind"], port=source["port"], manifest=record["manifest"],
                           digest=row["digest"], commit=origin["commit"], revision=revision,
                           origin=origin, expected_source=expected, discovery=row.get("discovery"))
            return _preview(db, base, data, actor, target, version, policy_hash)
        if source:
            require(_enabled(Grant(base, actor), source["host"]), "denied")
            require(source["repository"].casefold() == target["repository"].casefold(), "project_conflict")
        options = _settings(args, source)
        require(not source or settings(source) == options, "github_edit_required")
        target.update(options)
        port = args.get("port", source["port"] if source else None)
    with _snapshot(db, actor, target, port, pool, policy_hash, implicit="project" not in args) as parts:
        site, data, version = parts
        if target["project"] != app:
            require(target["project"] not in data["projects"], "project_conflict")
            expected = digest(None)
        version["expected_source"] = expected
        return _preview(db, site, data, actor, target, version, policy_hash)


def _accept(db, actor, data, expanded, record, plan, ref, expires):
    """Commit placement, registration and operation together under the writer lock."""
    from manager.api import accept
    require(db.in_transaction, "transaction_required")
    db.put("catalog", "github", data)
    db.put("project", record["project"], record)
    db.put("plan", ref, dict(plan, plan_ref=ref, expires_at=expires))
    return accept(db, expanded, Grant(expanded, actor), plan["action"], dict(plan_ref=ref), None)


def publish(db, actor, args):
    from manager.api import operation

    fields(args, "plan_ref")
    ref = label(args["plan_ref"])
    require(ref.startswith("git-"), "invalid_plan")
    with db.atomic():
        saved = db.get("github_preview", ref)
        require(saved["actor"] == actor, "denied")
        if db.get("plan", ref, False):
            return operation(db, Grant(db.site(), actor), args)
        require(saved["expires_at"] >= now(), "plan_expired")
        site, data = db.before_intake(), _catalog(db)
        require(saved["policy_hash"] == digest(site), "stale_plan")
        require(not db.pending(), "busy")
        expanded, record, plan, _ = _allocate(
            db, site, data, actor, saved["target"], saved["version"])
        require(plan["effect"]["fingerprint"] == saved["fingerprint"], "stale_plan")
        return _accept(db, actor, data, expanded, record, plan, ref, saved["expires_at"])


def release_unused(db, ref):
    # A previously live version, a retained deny or an unresolved job still
    # owns the allocation. Only terminal, reconciled removals can free it.
    dep = db.get("deployment", ref, False)
    if dep and (dep["state"] != "removed" or dep.get("ingress")):
        return
    data = _catalog(db)
    if data["slots"].pop(ref, None):
        db.put("catalog", "github", data)


def call(db, actor, action, args):
    if action == "preview_github":
        from manager.interaction import github_placement_error
        try:
            return preview(db, actor, args)
        except Refusal as error:
            return github_placement_error(db, actor, args, error)
    return {"publish_github": publish,
            "configure_environment": configure}[action](db, actor, args)
