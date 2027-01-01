"""One submission path for the CLI, the management UI and OI."""

from pathlib import Path

from manager import routing, ingress, resources, sources as origins
from manager.catalog import annotate, link_choices
from manager.plan import active, deployment_ref, preview, recheck, recommended_source, source_identity
from manager.provenance import unit_digests
from manager.state import Grant, now, page, public
from sdk.contract import CHANGES, ACTION_GROUP, Refusal, check, digest, label, new, require
from sdk.manifest import read_document


def visible(grant, record):
    require(
        grant.sees(record)
        and (
            not record.get("actor")
            or record["actor"] == grant.actor
            or grant.has("audit", "others")
        ),
        "not_found",
    )
    return public(record)


def operation(db, grant, args):
    if "plan_ref" in args:
        plan = db.get("plan", args["plan_ref"])
        visible(grant, plan)
        if not plan.get("operation_id"):
            return dict(status="not_accepted", plan_ref=args["plan_ref"])
        key = plan["operation_id"]
    else:
        key = args["operation_id"]
    return visible(grant, db.get("operation", key))


def _matching_probe(db, site, plan, prior):
    """Share work only while this caller's exact observation is in flight."""
    if prior.get("actor") != plan["actor"] or not prior.get("plan_ref"):
        return False
    original = db.get("plan", prior["plan_ref"], False)
    return (
        original is not None
        and original.get("operation_id") == prior["operation_id"]
        and original.get("args") == plan["args"]
        and original.get("bound") == plan["bound"]
        and original.get("site_hash") == digest(site)
    )


def accept(db, site, grant, action, args, request):
    if action == "healthcheck":
        dep = db.get("deployment", args["deployment"])
        grant.check(action, dep)
        require(dep["state"] == "running", "not_running")
        require(not dep.get("handed_off"), "group_frozen")
        if "incident" in args:
            require(
                db.get("incident", args["incident"])["deployment"] == dep["deployment"],
                "not_found",
            )
        key = "probe-" + digest([grant.actor, request]) if request else new("probe")
        plan = db.get("plan", key, False)
        if plan:
            require(plan["args"] == args, "request_conflict")
        else:
            plan = dict(
                actor=grant.actor,
                action=action,
                plan_ref=key,
                args=args,
                project=dep["project"],
                deployment=dep["deployment"],
                environment=dep["environment"],
                bound=dict(deployed=dep),
            )
    else:
        plan = db.get("plan", args["plan_ref"])
        require(plan["actor"] == grant.actor and plan["action"] == action, "denied")
        grant.approved(action, dict(plan, **plan["args"]))
    if plan.get("operation_id"):
        return visible(grant, db.get("operation", plan["operation_id"]))
    if action != "healthcheck":
        require(plan["expires_at"] >= now(), "plan_expired")
        recheck(db, site, grant, plan)
    joined = None
    for prior in db.pending().values():
        # Independent probes only record observations on their own deployment.
        # Keep same-project, mutation and uncertain-outcome fences intact.
        if (
            action == prior.get("action") == "healthcheck"
            and prior["status"] in ("queued", "running")
            and not prior.get("network_change")
            and prior.get("deployment")
        ):
            if prior["deployment"] != plan["deployment"] and prior["project"] != plan["project"]:
                continue
            if prior["deployment"] == plan["deployment"] and _matching_probe(db, site, plan, prior):
                joined = prior
                continue
        if (
            (prior.get("network_change") and "network" in plan["bound"])
            or prior["project"] == plan["project"]
            or (
                prior.get("environment")
                and prior.get("environment") == plan.get("environment")
            )
        ):
            require(
                False, "outcome_unknown" if prior["status"] == "unknown" else "busy"
            )
    if joined:
        # A replay of the second request after completion must still resolve to
        # the original operation, including its actual failure or incident.
        if request:
            plan.update(operation_id=joined["operation_id"], site_hash=digest(site))
            db.put("plan", plan["plan_ref"], plan)
        return visible(grant, joined)
    from manager.sharing import reserve
    reserve(db, plan)
    key = new("op")
    plan.update(operation_id=key, site_hash=digest(site))
    op = dict(
        status="queued",
        network_change="network" in plan["bound"],
        created=now(),
        steps=[],
        **{
            k: plan[k]
            for k in (
                "operation_id",
                "plan_ref",
                "actor",
                "project",
                "environment",
                "deployment",
                "action",
            )
            if k in plan
        },
    )
    for k in ("release_id", "data"):
        if k in plan["args"]:
            op[k] = plan["args"][k]
    db.put("plan", plan["plan_ref"], plan)
    db.put("operation", key, op)
    return op


def deployment_choices(site, grant, projects, deployments):
    """Return only selectable references, never the underlying site configuration."""

    def selectable(key):
        try:
            label(key)
            return True
        except Refusal:
            return False

    sources, slots = [], []
    registered = {
        k: v.get("source")
        for k, v in projects.items()
        if not v.get("removed") and selectable(k)
    }
    for key, source in site.get("sources", {}).items():
        project = source.get("project")
        if not (selectable(key) and selectable(project)):
            continue
        if not (grant.has("projects", project) and grant.has("sources", key)):
            continue
        current_source = registered.get(project) == key
        if source.get("github") and not current_source:
            continue
        if not current_source and not grant.has("actions", "save_project"):
            continue
        retired = set(source.get("retired", []))
        revisions = [
            r for r in source.get("revisions", {}) if r not in retired and selectable(r)
        ]
        item = dict(
            source=key, project=project, registered=current_source, revisions=revisions
        )
        if source.get("current") in revisions:
            item["current"] = source["current"]
        if current_source and projects[project].get("build_only"):
            item["build_only"] = True
        if source.get("upstream"):
            item["update_source"]=origins.describe(source)
        annotate(item, source, grant)
        sources.append(item)

    available = registered.keys() | {s["project"] for s in sources}
    for environment, env in site["environments"].items():
        if env.get("offline") or env.get("taken_over") or not selectable(environment):
            continue
        for name, slot in env.get("slots", {}).items():
            project = slot.get("project")
            if (
                slot.get("adopt_only")
                or project not in available
                or not selectable(name)
            ):
                continue
            ref = deployment_ref(environment, name)
            if ref in deployments and deployments[ref]["state"] != "removed":
                continue
            item = dict(environment=environment, project=project, name=name)
            if grant.sees(dict(item, deployment=ref)):
                slots.append(item)

    intents = ("start", "stop", "restart", "scale")
    return dict(
        sources=sources,
        slots=slots,
        actions=[a for a in ACTION_GROUP if grant.has("actions", a)],
        intents=[i for i in intents if grant.has("intents", i)],
    )


def discover(db, site, grant, args):
    from manager import units
    rows = []
    tables = {}
    q = args.get("query", "").casefold()
    repository = q.strip().rstrip("/").removesuffix(".git")
    entry_by_dep = {}
    if site.get("edge_control") and grant.has("actions", "status"):
        from manager import edge_control
        net = edge_control.desired(db)
        for rule in net["routes"].values():
            if edge_control.permits_route(grant, net, rule):
                entry_by_dep.setdefault(rule["deployment"], []).append(rule)
    for kind in ("project", "environment", "deployment"):
        if args.get("kind", kind) != kind:
            continue
        tables[kind] = site["environments"] if kind == "environment" else db.all(kind)
        if kind == "deployment":
            remote = units.remote_index(db)
        for key, data in tables[kind].items():
            item = {kind: key}
            for k in (
                "project",
                "environment",
                "name",
                "health",
                "version",
                "release_id",
                "state",
                "revision",
                "display_name", "description", "replicas", "rolling", "build_only",
                "capabilities",
                "purpose",
                "observed_at",
            ):
                if k in data:
                    item[k] = data[k]
            if data.get("removed") or not grant.sees(item):
                continue
            if kind == "deployment" and ingress.infrastructure(site, data):
                item["infrastructure"] = True
                display = (
                    site["environments"][data["environment"]]["ingress"]["projects"]
                    .get(data["project"], {})
                    .get("display_name")
                )
                if display:
                    item["name"] = display
            if any(
                item.get(k, args[k]) != args[k]
                for k in ("project", "environment")
                if k in args
            ):
                continue
            hosts = set()
            if (
                kind == "deployment"
                and data.get("ingress")
                and data.get("state") != "removed"
            ):
                hosts = {r["domain"] for r in data["ingress"] if not r.get("deny")}
                routes = routing.paths(site, data)
                item.update(
                    domains=sorted(hosts),
                    routes=routes,
                    route_services=sorted({r["service"] for r in routes}),
                    ingress_status=data.get("ingress_status"),
                    edges=sorted({e for r in routes for e in r["edges"]}),
                    tunnels=sorted({t for r in routes for t in r["tunnels"]}),
                )
            if kind == "deployment" and key in entry_by_dep:
                entries = entry_by_dep[key]
                hosts.update(r["domain"] for r in entries if r["domain"])
                item.update(domains=sorted(hosts), entry_count=len(entries),
                            edges=sorted(set(item.get("edges", [])) | {e for r in entries for e in r["edges"]}))
            # Only match repository URLs the caller can see on application details.
            by_repository = False
            if (kind == "project" and repository.startswith("https://github.com/") and
                    grant.has("actions", "status") and data.get("source") and
                    grant.has("sources", data["source"])):
                source = site["sources"].get(data["source"], {})
                by_repository = repository == (origins.describe(source).get("repository") or "").casefold()
            if (
                not q
                or by_repository
                or q in str(item).casefold()
                or any(ingress.matches(h, q.rstrip(".")) for h in hosts)
            ):
                if kind == "deployment":
                    describe_units(db, site, data, item)
                    units.include_remote(data, item, units.remote_members(remote, data))
                    if grant.has("actions", "status"):
                        add_consistency(db, site, grant, data, item, summary=True)
                if grant.has("actions","status"):
                    origins.decorate(db,site,grant,kind,data,item)
                rows.append(dict(item, kind=kind))
    if "project" in tables and not args.get("include_choices") and "environment" not in args:
        from manager import distribution
        known = {row["project"] for row in rows if row["kind"] == "project"}
        for app in distribution.applications(site, grant):
            if app in known or args.get("project", app) != app or q not in app.casefold():
                continue
            rows.append(dict(kind="project", project=app, build_only=True, delivery=["registry"]))
    result = page(rows, grant.actor, args)
    if (
        args.get("include_choices")
        and args.keys() <= {"limit", "include_choices"}
        and grant.has("actions", "status")
    ):
        if grant.has("actions", "preflight"):
            result["choices"] = deployment_choices(
                site, grant, tables["project"], tables["deployment"]
            )
            if site.get("github"):
                from manager import intake
                catalog = intake.choices(db, site, grant)
                if catalog:
                    result["choices"]["onboarding"] = catalog
        from manager.machine import local_environment
        local = local_environment(site)
        if grant.has("actions", "manage_hosts") or local and grant.has("environments", local):
            result.setdefault("choices", {})["hosts"] = True
        if site.get("edge_control") or site.get("network"):
            result.setdefault("choices", {})["network"] = True
        links = link_choices(site, grant)
        if links:
            result.setdefault("choices", {})["links"] = links
    if args.get("include_choices") and args.keys() <= {"limit", "include_choices"}:
        from manager import distribution
        visible = distribution.applications(site, grant)
        if visible:
            result.setdefault("choices", {})["distribution"] = dict(applications=visible)
    return result


def query(db, site, grant, action, args):
    if action == "discover":
        return discover(db, site, grant, args)
    if action == "get_operation":
        return operation(db, grant, args)
    if action == "diagnose":
        if "operation_id" in args:
            op = operation(db, grant, args)
            require(
                "deployment" not in args or op.get("deployment") == args["deployment"],
                "not_found",
            )
        else:
            op = next(
                (
                    v
                    for v in db.all("operation").values()
                    if v.get("deployment") == args["deployment"]
                ),
                None,
            )
            require(op, "not_found")
            visible(grant, op)
        view = args.get("view", "summary")
        require(view in ("summary", "logs", "metrics"))
        if view == "logs":
            require(grant.has("audit", "logs"), "denied")
            return page(
                [s for s in op["steps"] if str(s["at"]) >= args.get("since", "")],
                grant.actor,
                args,
            )
        return dict(
            status=op["status"],
            code=op.get("code"),
            steps=len(op["steps"]),
            duration_ms=op.get("finished", now()) - op["created"],
            recovery=op.get("recovery"),
            **{
                k: op[k]
                for k in ("public_checks", "ingress_error", "ingress_status", "ingress", "added_lines")
                if k in op
            },
            **(
                {
                    "current": routing.paths(
                        site, visible(grant, db.get("deployment", op["deployment"]))
                    )
                }
                if op.get("deployment")
                and db.get("deployment", op["deployment"], False)
                else {}
            ),
        )
    if action == "check_updates":
        dep = db.get("deployment", args["deployment"])
        grant.check(action, dep)
        info = db.get("project", dep["project"])
        require(args.get("component", "project") == "project", "unknown_component")
        require(grant.has("sources", info["source"]), "source_denied")
        running = db.get("release", dep["release_id"])
        require(running["project"] == dep["project"]
                and running.get("release_id") == dep["release_id"], "bad_release")
        require(grant.has("sources", running["source"]), "source_denied")
        current = source_identity(running)
        candidate = recommended_source(site, info)
        result = dict(
            current_release_id=dep["release_id"],
            current=current["revision"],
            current_source=current["source"],
            current_manifest=current["manifest"],
            current_digest=current["digest"],
            candidate=candidate["revision"],
            source=candidate["source"],
            candidate_manifest=candidate["manifest"],
            candidate_digest=candidate["digest"],
            change=current != candidate,
            **origins.comparison(site,grant,running,candidate),
        )
        add_consistency(db, site, grant, dep, result)
        if result.get("consistency", {}).get("blockers"):
            result.update(change=False, update_state="blocked", hint=result["consistency"]["hint"])
            if "observed_container" in result["consistency"]["blockers"]:
                result["dependencies"] = {name: item["ref"] for name, item in dep["bindings"].items()
                                          if grant.has("deployments" if item["mode"] == "shared" else "resources",
                                                       item["ref"])}
        return result
    target = args["target"]
    kind, key = next(iter(target.items()))
    grant.check(action, target)
    if action == "history":
        table = args.get("kind", "operation")
        require(table in ("operation", "release", "backup", "incident"))
        result = []
        for ref, item in db.all(table).items():
            if args.get("ref", ref) != ref:
                continue
            if item.get(kind) != key and not (
                kind == "deployment"
                and table == "release"
                and ref in visible(grant, db.get(kind, key))["versions"]
            ):
                continue
            try:
                result.append(origins.decorate(db,site,grant,table,item,visible(grant,item)))
            except Refusal:
                continue
        if "ref" in args:
            require(result, "not_found")
            return result[0]
        return page(result, grant.actor, args)
    if kind == "environment":
        env = site["environments"].get(key)
        require(env, "not_found")
        return dict(
            environment=key,
            resources=resources.catalog(db, env, key, active(db), grant),
            **(
                {"network": routing.catalog(site, key, grant)}
                if env.get("ingress")
                else {}
            ),
            **{
                k: env[k]
                for k in ("offline", "capabilities", "available", "observed_at")
                if k in env
            },
        )
    record=db.get(kind,key)
    answer = origins.decorate(db,site,grant,kind,record,visible(grant,record))
    if kind == "project":
        answer["endpoints"] = sorted(
            {
                name
                for envname, env in site["environments"].items()
                if grant.has("environments", envname)
                for name in env.get("ingress", {})
                .get("projects", {})
                .get(key, {})
                .get("endpoints", [])
                if grant.has("endpoints", name)
            }
        )
    if kind == "deployment":
        if ingress.infrastructure(site, answer):
            answer["infrastructure"] = True
            display = (
                site["environments"][answer["environment"]]["ingress"]["projects"]
                .get(answer["project"], {})
                .get("display_name")
            )
            if display:
                answer["name"] = display
        # The infrastructure display name is not necessarily the runtime slot.
        describe_units(db, site, record, answer)
        from manager import units
        units.include_remote(record, answer, units.remote_members(units.remote_index(db), record))
        add_consistency(db, site, grant, record, answer)
        if answer.get("ingress"):
            answer["routes"] = routing.paths(site, answer)
        if site.get("edge_control"):
            from manager import edge_control
            answer["entry_routes"] = edge_control.inspect(db, site, grant, dict(deployment=key))["routes"]
        answer.pop("versions", None)
        answer["maintenance"] = db.get("monitor", key, False)
        answer["maintenance_error"] = db.get("monitor_error", key, False)
        answer["consumers"] = [
            k
            for k, v in active(db).items()
            if grant.sees(v)
            and any(key in (d.get("ref"), d.get("provider")) for d in v["bindings"].values())
        ]
        review = answer.get("consistency")
        if review and "observed_at" in review:
            answer["observed_at"] = review["observed_at"] * 1000
            answer["stale"] = review["state"] != "verified"
        else:
            answer["stale"] = not answer.get("observed_at") or now() - answer["observed_at"] > 60000
    answer["pending"] = [
        oid for oid, v in db.pending().items() if v.get(kind) == key and grant.sees(v)
    ]
    return answer


def _provenance(site, release, unit, digest):
    """Look up an exact release and unit, independent of the default source."""
    rid = release.get("release_id")
    index = site.get("provenance")
    by_unit = index.get(rid) if isinstance(index, dict) else None
    record = by_unit.get(unit) if isinstance(by_unit, dict) else None
    if (not isinstance(record, dict) or record.get("digest") != digest
            or record.get("unit") != unit or record.get("release_id") != rid
            or record.get("source") != release.get("source")
            or record.get("project") != release.get("project")):
        return {}, "unverified"
    if record.get("repository") and record.get("commit"):
        return record, "verified"
    return record, "partial" if record.get("repository") else "unverified"


def _unit(
    site, release, unit, kind, digest, *, package=None, version=None, members=None,
    host=None, channel=None,
):
    record, status = _provenance(site, release, unit, digest)
    item = dict(kind=kind, digest=digest, provenance_status=status)
    if status == "verified":
        item["github_verified"] = record.get("github_verified") is True
    if package:
        item["package"] = package
    if host and channel:
        item.update(host=host, channel=channel)
    if version is not None:
        item["version"] = str(version)
    elif record.get("version"):
        item["version"] = str(record["version"])
    if members:
        item["members"] = list(members)
    for key in ("repository", "commit", "source_path", "package_sha256", "note"):
        if record.get(key):
            item[key] = record[key]
    return item


def add_consistency(db, site, grant, dep, result, *, summary=False):
    from manager.adoption import describe
    if dep.get("state") != "removed" and dep.get("release_id"):
        slot = site["environments"].get(dep["environment"], {}).get("slots", {}).get(dep["name"], {})
        if any("managed_compose" in u for u in slot.get("units", {}).values()):
            result.update(runtime="compose", strategy="in_place")
        view = describe(db, site, grant, dep, summary=summary)
        if view:
            result["consistency"] = view
            if view["state"] not in ("verified", "probe_only") and ("health" in result or "running_replicas" in result):
                result.update(running_replicas=None, registered_health=result.get("health"),
                              health=view.get("observed_health", "unknown"))


def describe_units(db, site, deployment, result):
    from manager.units import cluster_snapshot, members

    release = db.get("release", deployment.get("release_id"), False)
    slot = site["environments"].get(deployment.get("environment"), {}).get("slots", {}).get(deployment.get("name"), {})
    result["max_replicas"] = slot.get("max_replicas")
    if deployment.get("deployment") == site.get("self_deployment_ref") and site.get("self_deployment_ref"):
        result["self_managed"] = True
    services, versions = deployment_units(db, site, deployment, release=release)
    if deployment.get("handed_off"):
        services = [name for name in services if name not in deployment["handed_off"]]
        versions = {k: v for k, v in versions.items() if k in services}
        result.update(services=services, unit_versions=versions, unit_count=len(services),
                      running_replicas=None, group_frozen=True)
        return
    if services:
        result["services"] = services
    if versions:
        result["unit_versions"] = versions
    if snapshot := cluster_snapshot(db, site, deployment):
        _, counts = snapshot
        result.update(counts)
        return
    # A normal workload's scale target applies per unit, including fixed members.
    state = deployment.get("state")
    if state in ("stopped", "removed"):
        result["running_replicas"] = 0
    elif state == "running" and isinstance(release, dict) and isinstance(release.get("spec"), dict):
        env = site["environments"].get(deployment.get("environment"), {})
        slot = env.get("slots", {}).get(deployment.get("name"))
        if slot and slot.get("project") == deployment.get("project") and release.get("project") == deployment.get("project"):
            from collections import Counter
            counts = Counter(r["unit"] for r in members(site, deployment, release))
            if len(counts) > 1:
                result.update(unit_count=len(counts), unit_replicas=dict(counts))
            if counts:
                result["running_replicas"] = (next(iter(counts.values()))
                                              if len(set(counts.values())) == 1 else None)


def deployment_units(db, site, deployment, *, release=None):
    """Per-unit identity. The deployment revision never stands in for a unit version."""
    if release is None:
        release = db.get("release", deployment.get("release_id"), False)
    if not isinstance(release, dict) or not isinstance(release.get("spec"), dict):
        return [], {}
    spec = release["spec"]
    if (release.get("release_id", deployment.get("release_id")) != deployment.get("release_id")
            or release.get("project") != deployment.get("project", release.get("project"))):
        return [], {}
    identities = unit_digests(release)
    compose = spec.get("compose")
    if isinstance(compose, dict):
        steps = compose.get("steps")
        if not isinstance(steps, list):
            return [], {}
        services, versions = [], {}
        for step in steps:
            if not isinstance(step, dict) or "service" not in step:
                continue
            name = step["service"]
            services.append(name)
            if name in identities:
                versions[name] = _unit(site, release, name, "compose", identities[name])
        return services, versions
    document = spec.get("document")
    if not isinstance(document, dict):
        return [], {}
    units = document.get("units")
    artifacts = document.get("artifacts")
    sequence = spec.get("sequence")
    if not isinstance(units, dict) or not isinstance(artifacts, dict):
        return [], {}
    if not isinstance(sequence, list):
        sequence = list(units)
    slot = (
        site.get("environments", {})
        .get(deployment.get("environment", ""), {})
        .get("slots", {})
        .get(deployment.get("name", ""), {})
    )
    configured = slot.get("units")
    if not isinstance(configured, dict):
        configured = {}
    services, versions = [], {}
    for name in sequence:
        unit = units.get(name)
        if not isinstance(unit, dict) or unit.get("provider") != "oic":
            continue
        artifact = artifacts.get(unit.get("artifact"))
        conf = configured.get(name)
        if not isinstance(artifact, dict) or not isinstance(conf, dict):
            continue
        services.append(name)
        digest = identities.get(name)
        if not digest:
            continue
        version = None
        releases = conf.get("releases")
        if isinstance(releases, dict):
            path = releases.get(digest)
            if isinstance(path, str) and path:
                try:
                    manifest = read_document(Path(path))
                    for section in ("app", "bundle"):
                        value = (manifest.get(section) or {}).get("version")
                        if value is not None:
                            version = value
                            break
                except (OSError, ValueError, Refusal, AttributeError):
                    version = None
        package = artifact.get("package")
        bundle = isinstance(package, str) and package.startswith("bundle:")
        members = conf.get("bundle_packages") if bundle else None
        local = conf.get("local") if isinstance(conf.get("local"), dict) else {}
        versions[name] = _unit(
            site,
            release,
            name,
            "bundle" if bundle else "oiapp",
            digest,
            package=package,
            version=version,
            members=members if isinstance(members, list) else None,
            host=conf.get("host") or local.get("host"),
            channel=conf.get("channel") or local.get("channel"),
        )
    return services, versions


def compose_services(db, deployment):
    return deployment_units(db, {}, deployment)[0]


def call(db, actor, action, args, request=None):
    if isinstance(action, str) and (action.startswith("interaction.") or action in
                                    {"options", "preview", "apply", "inspect", "docs"}):
        from manager.interaction import interact
        return interact(db, actor, action.removeprefix("interaction."), args, request)
    check(action, args)
    checked=origins.refresh(db,actor,args) if action=="check_updates" else None
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        grant.check(action, args)
        if action == "preflight":
            return preview(db, site, grant, args)
        if action in CHANGES or action == "healthcheck":
            return accept(db, site, grant, action, args, request)
        result=query(db, site, grant, action, args)
        if action == "check_updates":
            if isinstance(checked, dict):
                from providers import github_managed
                if not github_managed.read_scope(db, site, actor):
                    checked = None
            return origins.checked(result, checked)
        return result
