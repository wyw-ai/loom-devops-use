"""Build the same immutable proposal for preview, acceptance and the first executor step."""

import os
import re

from manager import ingress, routing, resources
from manager.state import now
from providers.runtime import config_for, resolve, root_for
from sdk.contract import Refusal, digest, new, require


def compatible_data(slot, previous, candidate):
    """Only bridge exact reviewed snapshots or matching main CI contracts, in either direction."""
    if "data_contract" not in slot:
        return slot.get("compatible") is True
    policy = slot["data_contract"]
    if not isinstance(policy, dict) or not all(
        isinstance(policy.get(k), str) and policy[k] for k in ("source", "repository", "artifact", "revision")
    ) or not re.fullmatch("[a-f0-9]{40}", policy["revision"]):
        return False

    def approved(row):
        if not row or row.get("source") != policy["source"]:
            return False
        reviewed = policy.get("reviewed", {})
        if (isinstance(reviewed, dict) and isinstance(row.get("digest"), str)
                and re.fullmatch("[a-f0-9]{64}", row["digest"])
                and reviewed.get(row["revision"]) == row["digest"]):
            return True
        proof = row.get("origin")
        return (isinstance(proof, dict) and proof.get("verified") is True
                and proof.get("kind") == "github_release" and proof.get("ref") == "main"
                and all(proof.get(k) == policy[k] for k in ("repository", "artifact"))
                and type(proof.get("run_id")) is int and proof["run_id"] > 0
                and isinstance(proof.get("dependencies"), dict)
                and proof["dependencies"].get("data-contract") == policy["revision"])

    return approved(previous) and approved(candidate)


def deployment_ref(environment, name):
    return "dep-" + digest([environment, name])[:24]


def active(db):
    return {
        key: d for key, d in db.all("deployment").items() if d["state"] != "removed"
    }


def source_identity(record):
    """A revision string only names a snapshot inside its own source."""
    return {k: record[k] for k in ("source", "revision", "digest", "manifest")}


def recommended_source(site, model):
    """Inspect the approved snapshot metadata. The build will verify its bytes."""
    source = site["sources"].get(model["source"])
    require(source and source.get("project") == model["project"], "unknown_source")
    revision = source.get("current")
    require(revision not in source.get("retired", []), "offline_restore_required")
    row = source.get("revisions", {}).get(revision)
    require(row and row.get("digest"), "unknown_revision")
    return dict(source=model["source"], revision=revision, digest=row["digest"],
                manifest=model["manifest"])


def obsolete(db, dep):
    refs = set()
    for d in active(db).values():
        refs.update((d.get("release_id"), d.get("previous")))
    for b in db.all("backup").values():
        refs.add(b["release_id"])
    for op in db.pending().values():
        refs.add(op.get("release_id"))
    return [
        k
        for k, v in db.all("release").items()
        if v["project"] == dep["project"]
        and k in dep["versions"]
        and k not in refs
        and not v.get("pruned")
    ]


def self_network_unchanged(bound):
    """A Manager roll may retain the current gateway snapshot, never switch it."""
    network = bound.get("network")
    return not bound.get("entry_change") and (
        network is None or (
            network.get("changed") is False
            and network["baseline"] == network["target"]
            and not network["resources"]["prepare"]
            and not network["resources"]["commit"]
        )
    )


def proposal(db, site, grant, action, args, *, project_record=None, inspection_cache=None):
    def candidate_for(record, revision):
        # Reuse a read within one read-only suite inspection. Apply and normal
        # previews always check the full source again.
        if inspection_cache is None:
            return resolve(site, record, revision)
        cache_key = (record["source"], record["project"], record["manifest"], revision)
        if cache_key not in inspection_cache:
            inspection_cache[cache_key] = resolve(site, record, revision)
        return inspection_cache[cache_key]
    grant.check("preflight", args)
    from manager.sources import restrict
    restrict(grant,action,args,site,db)
    members = active(db)
    existing = args.get("deployment")
    dep = members.get(existing)
    if existing:
        require(dep and grant.sees(dep), "not_found")
        require(not dep.get("handed_off"), "group_frozen")
        if action in ("publish", "deploy", "rollback", "change_runtime", "restore", "undeploy"):
            from manager import fleet
            from manager.adoption import probe_only
            require(not probe_only(db, site, dep), "adoption_blocked", blockers=["probe_only"])
            require(not any(j.get("deployment") == existing and fleet.live(j)
                            for j in db.all("fleet_job").values()), "host_in_use")
            if not (action == "change_runtime" and args.get("intent") == "restart"):
                require(not any(i["deployment"] == existing for i in fleet.instances(db)),
                        "remote_replicas_active")
        slot = site["environments"][dep["environment"]].get("slots", {}).get(dep["name"], {})
        require(action == "set_ingress" or not any("observation" in u for u in slot.get("units", {}).values()),
                "adoption_blocked", blockers=["observed_container"])
    if dep and action != "set_ingress":
        require(not ingress.infrastructure(site, dep), "infrastructure_managed")
    project = dep["project"] if dep else args["project"]
    envname = dep["environment"] if dep else args.get("environment")
    info = dict(project=project)
    if envname:
        info.update(
            environment=envname,
            deployment=existing or deployment_ref(envname, args["name"]),
        )
    grant.check("preflight", info)
    model = project_record or db.get("project", project, False)
    if model and model.get("removed"):
        model = None
    effect = dict(
        action=action, target=info, retained=["persistent_data", "backups", "history"]
    )
    lock = dict(
        site=digest(site),
        model=model,
        action=action,
        args=args,
        actor=grant.actor,
        dep=dep,
    )
    bound = {}
    if action == "save_project":
        updating = args["mode"] == "update"
        require(updating == bool(model), "project_conflict")
        require(
            not model or args["expected_revision"] == model["revision"],
            "stale_revision",
        )
        source = site["sources"].get(args["source"])
        require(source and grant.has("sources", args["source"]), "source_denied")
        require(not model or grant.has("sources", model["source"]), "source_denied")
        require(not source.get("github") and not (
            model and site["sources"].get(model["source"], {}).get("github")
        ), "github_managed")
        version = model["revision"] + 1 if model else 1
        path = args.get("manifest", model["manifest"] if model else "deploy/deployment.yaml")
        if source.get("format") == "compose":
            require(args.get("manifest", "rollout.json") == "rollout.json", "invalid_manifest")
            path = "rollout.json"
        record = dict(
            project=project,
            source=args["source"],
            revision=version,
            manifest=path,
        )
        if model and (model["source"], model["manifest"]) != (record["source"], path):
            from manager import adoption, source_binding
            for key, deployment in members.items():
                if deployment["project"] != project or not (db.get("adoption", key, False)
                        or adoption.probe_only(db, site, deployment)):
                    continue
                require(grant.sees(deployment) and grant.has("actions", "status"), "denied")
                view = adoption.describe(db, site, grant, deployment, summary=True)
                require(view["state"] == "verified" and
                        set(view["blockers"]) <= {"source_unbound"}, "adoption_blocked")
                running = db.get("release", deployment["release_id"])
                selection = source_binding.plan(site, model, running, grant=grant)
                require(selection["source"] == record["source"] and selection["manifest"] == path,
                        "source_binding_conflict")
                lock.setdefault("observations", {})[key] = db.get("adoption", key)["fingerprint"]
        if model:
            record.update({k: model[k] for k in ("display_name", "description") if k in model})
        first = candidate_for(record, source["current"])
        from manager.builds import describe
        record = describe(record, first["spec"].get("application"))
        effect["source_digest"] = first["digest"]
        effect.update(
            previous_registration=(
                {key: model[key] for key in ("source", "manifest", "revision")} if model else None
            ),
            registration=record,
            registration_scope="future_builds",
            affected_deployments=sorted(
                key for key, d in members.items()
                if d["project"] == project and grant.sees(d) and grant.has("actions", "status")
            ),
        )
        bound["record"] = record
    else:
        require(model, "unknown_project")
        if action == "remove_project":
            require(args["expected_revision"] == model["revision"], "stale_revision")
            require(
                all(d["project"] != project for d in members.values()), "project_in_use"
            )
        if action in ("publish", "build"):
            require(grant.has("sources", model["source"]), "source_denied")
            candidate = candidate_for(model, args["revision"])
            if action == "build" and "build_target" in args:
                from manager.builds import bind
                bound["package"] = bind(candidate, args)
                effect["package"] = bound["package"]
            else:
                require(candidate["spec"]["sequence"], "build_target_required")
            if candidate["spec"].get("application"):
                effect.update(discovery=candidate["spec"]["application"])
                require(not candidate["spec"]["missing"], "deployment_inputs_required",
                        missing=candidate["spec"]["missing"])
            bound["candidate"] = candidate
            effect["source_digest"] = candidate["digest"]
        if action in ("deploy", "rollback"):
            if action == "rollback":
                require(args["release_id"] in dep["versions"], "not_recoverable")
            candidate = db.get("release", args["release_id"])
            require(not candidate.get("package"), "not_deployable")
            require(
                candidate["project"] == project and not candidate.get("pruned")
                and candidate.get("release_id") == args["release_id"],
                "bad_release",
            )
            # A changed default cannot rewrite successful deployment history.
            # Only rollback can select a previous source, never a fresh deploy.
            require(
                (action == "rollback" or candidate["source"] == model["source"])
                and grant.has("sources", candidate["source"]),
                "source_denied",
            )
            root_for(site, candidate)
            bound["candidate"] = candidate
            effect["candidate_release"] = dict(
                release_id=args["release_id"], **source_identity(candidate)
            )
    if envname:
        env = site["environments"].get(envname)
        require(env and not env.get("offline"), "environment_offline")
        ref = info["deployment"]
        if not dep:
            require(ref not in members, "deployment_exists")
            dep = dict(
                **info,
                name=args["name"],
                versions={},
                bindings={},
                policy_revision=0,
                revision=0,
                state="new",
                health="unknown",
                policy={},
                capabilities=env.get("slots", {})
                .get(args["name"], {})
                .get("capabilities", []),
            )
        lock["peers"] = [
            d
            for d in members.values()
            if d["environment"] == envname
            or any(b.get("ref") == ref for b in d["bindings"].values())
        ]
        if existing:
            from manager.adoption import protect
            protect(db, site, grant, dep, action, lock)
            # An enrolled receipt can only be renewed on a running instance.
            # Do not strand an operator without a verifiable start path.
            if action == "change_runtime" and args["intent"] == "stop" and "observation" in lock:
                raise Refusal("adoption_blocked", blockers=["stopped_baseline_unsupported"],
                              hint="接管核对依赖运行中的实例，暂不支持单独停机。")
        if action in ("deploy", "publish", "rollback"):
            require(not env.get("taken_over"), "in_use")
            spec = candidate["spec"]
            options = args.get("bindings", {})
            if action == "rollback":
                options = {k: {f: v[f] for f in ("mode", "ref") if f in v}
                           for k, v in dep["versions"][args["release_id"]].items()}
            from manager import placement
            selected, totals, choices = placement.resolve(db, env, members, grant, dep, spec, options)
            if choices and action != "rollback":
                effect["dependency_choices"] = choices
            require(
                all(grant.has("modes", item["mode"]) for item in selected.values()),
                "binding_denied",
            )
            require(
                all(item.get("ref") != ref for item in selected.values()),
                "self_dependency",
            )
            for resource, n in totals.items():
                used = sum(
                    d.get("reservations", {}).get(resource, 0)
                    for k, d in members.items()
                    if k != ref and d["environment"] == envname
                )
                require(
                    used + n <= env["available"][resource],
                    "quota_exceeded",
                    resource=resource,
                )
            slot = config_for(env, dep["name"], candidate)
            if ("state_mounts" in args or dep.get("state_mounts")
                    or any("state_mounts" in unit for unit in slot.get("units", {}).values())):
                from providers import state_mounts
                try:
                    mounts, menu = state_mounts.resolve(db, site, grant, slot, dep, args.get("state_mounts", {}))
                except Refusal as error:
                    if choices:
                        error.details.update(dependency_choices=choices)
                    raise
                if mounts:
                    dep["state_mounts"] = mounts
                if menu and action != "rollback":
                    effect["state_choices"] = menu
            if ref == site.get("self_deployment_ref") and os.getenv("LOOM_CLUSTER_NODES"):
                from manager.fabric import nodes
                effect.update(runtime="cluster", replicas=len(nodes()), units=["Manager", "Executor"],
                              strategy="owner_last", min_ready_seconds=5)
            elif dep.get("rolling"):
                from manager.rollout import policy
                count = dep["replicas"]
                strategy = policy(slot, dep, {"replicas": count})
                effect.update(replicas=count, rolling=strategy, min_ready=count-strategy["max_unavailable"])
            require(
                existing or not slot.get("adopt_only"), "explicit_adoption_required"
            )
            if any(b["mode"] == "dedicated" for b in selected.values()):
                require(slot.get("sandbox"), "sandbox_unavailable")
            if existing:
                previous = db.get("release", dep["release_id"])
                if slot.get("data") and dep["state"] != "new":
                    require(compatible_data(slot, previous, candidate), "migration_review_required")
                require(
                    spec["sequence"] == previous["spec"]["sequence"],
                    "topology_change_requires_handoff",
                )
                require(selected == dep["bindings"], "binding_change_requires_handoff")
                if any("allocation" in b for b in selected.values()):
                    resources.check_existing(db, env, members, grant, dep)
                    old_files = resources.runtime_slot(db, slot, dep, previous)["_binding_files"]
                    new_files = resources.runtime_slot(db, slot, dep, candidate)["_binding_files"]
                    require(old_files == new_files, "binding_change_requires_handoff")
                root_for(site, previous)
            dep.update(bindings=selected, reservations=totals)
            resources.runtime_slot(db, slot, dep, candidate)
            effect.update(
                assembly=resources.describe(db, selected, members),
                bindings=selected,
                resources=totals,
                sequence=spec["sequence"],
                previous=dep.get("release_id"),
            )
            if (
                dep.get("release_id")
                and dep["release_id"] == args.get("release_id")
                and dep["health"] == "healthy"
                and dep["state"] == "running"
            ):
                effect["no_change"] = True
        else:
            release = db.get("release", dep["release_id"])
            slot = config_for(env, dep["name"], release)
            if action == "undeploy" or (action == "change_runtime" and args["intent"] != "stop"):
                resources.check_existing(db, env, members, grant, dep, releasing=action == "undeploy")
            if action == "set_policy":
                require(
                    args["expected_revision"] == dep["policy_revision"],
                    "stale_revision",
                )
                edits = args["changes"]
                require(
                    "window" not in edits or edits["window"] in site.get("windows", []),
                    "window_denied",
                )
                require(
                    set(edits.get("auto_update", [])) <= set(slot.get("updates", [])),
                    "component_denied",
                )
                require(
                    set(edits.get("checks", [])) <= slot.get("checks", {}).keys(),
                    "probe_missing",
                )
            if action == "change_runtime":
                if args["intent"] == "scale":
                    require(not dep.get("state_mounts") or args["replicas"] == 1, "state_requires_single_instance")
                    from manager.rollout import profile, policy
                    runtime = profile(slot).get("runtime")
                    require(
                        0 < args["replicas"] <= slot.get("max_replicas", 0)
                        and slot.get("units")
                        and all(
                            runtime == "oic" or (v["provider"] == "native" and ("members" not in v
                                                            or len(v["members"]) >= args["replicas"]))
                            or (
                                v["provider"] == "docker"
                                and len(v.get("members", [])) >= args["replicas"]
                            )
                            for v in slot["units"].values()
                        ),
                        "scale_unsupported",
                    )
                    effect["replicas"] = args["replicas"]
                    if chosen := policy(slot, dep, args):
                        effect.update(runtime=runtime, rolling=chosen,
                                      min_ready=args["replicas"] - chosen["max_unavailable"])
                effect["no_change"] = (args["intent"], dep["state"]) in (
                    ("start", "running"),
                    ("stop", "stopped"),
                )
                effect["intent"] = args["intent"]
            if action == "undeploy" or args.get("intent") == "stop":
                resources.protect(db, ref, members, action == "undeploy")
                if action == "undeploy":
                    effect["assembly"] = resources.describe(db, dep["bindings"], members, release=True)
            if action in ("backup", "restore"):
                # Chat's legacy directory is retained for migration checks
                # only. A filesystem snapshot would omit all PostgreSQL data.
                if slot.get("local_service") == "chat":
                    require("db" in slot["units"]["chat"]["config"], "external_backup_required")
                if slot.get("local_service") == "registry":
                    require("postgres_dsn_file" not in slot["units"]["registry"]["config"],
                            "external_backup_required")
                require(args["data"] in slot.get("data", {}), "unknown_data")
                require(
                    dep["state"] == "stopped"
                    or (action == "restore" and args["destination"] == "new"),
                    "stop_writes_first",
                )
                if action == "restore":
                    b = db.get("backup", args["backup_id"])
                    require(
                        b["deployment"] == ref
                        and b["data"] == args["data"]
                        and b["verified"]
                        and b["release_id"] == dep["release_id"],
                        "incompatible_backup",
                    )
                    effect["destination"] = args["destination"]
            if action == "prune":
                effect["candidates"] = obsolete(db, dep)
                effect["no_change"] = not effect["candidates"]
        if site.get("edge_control") and existing:
            from manager import edge_control
            target_release = candidate if action in ("publish", "deploy", "rollback") else release
            edge_control.validate_deployment(db, site, dep, target_release, action, args, lock)
        route_args = args
        if site.get("edge_control") and action in ("deploy", "publish") and args.get("ingress"):
            from manager import edge_control
            route_args = edge_control.plan_entry(db, site, grant, dep, candidate, args, bound, effect)
        routing.propose(
            db,
            site,
            grant,
            dep,
            candidate if action in ("publish", "deploy", "rollback") else release,
            action,
            route_args,
            bound,
            effect,
        )
        bound["deployed"] = dep
        if action in ("publish", "deploy", "rollback", "change_runtime", "undeploy") and any(
                "managed_compose" in u for u in slot.get("units", {}).values()):
            effect.update(runtime="compose", strategy="in_place", replicas=1, min_ready=0)
        if (ref == site.get("self_deployment_ref") and os.getenv("LOOM_CLUSTER_NODES")
                and action in ("publish", "deploy", "rollback")):
            require(self_network_unchanged(bound), "unsupported_self_change")

    def stable(entry):
        if not entry:
            return entry
        return {
            k: v
            for k, v in entry.items()
            if k
            not in (
                "public_checks",
                "ingress_status",
                "ingress_observed_at",
                "ingress_retry_at",
                "ingress_error",
            )
        }

    pinned = dict(
        lock, dep=stable(lock["dep"]), peers=[stable(v) for v in lock.get("peers", [])]
    )
    # Reserving a shared role on accept removes alternatives from the menu.
    # Bind the actual selection (including state claims), not unchosen UI options.
    impact = {k: v for k, v in effect.items() if k not in ("dependency_choices", "state_choices")}
    effect["fingerprint"] = digest(
        [pinned, impact, dict(bound, deployed=stable(bound.get("deployed")))]
    )
    return dict(
        **info, actor=grant.actor, action=action, args=args, bound=bound, effect=effect
    )


def preview(db, site, grant, args, *, registration=None):
    action = args["action"]
    try:
        record = None
        if registration:
            require(action == "publish" and registration["mode"] == "create"
                    and args["input"].get("project") == registration["project"], "invalid_input")
            grant.approved("save_project", registration)
            record = proposal(db, site, grant, "save_project", registration)["bound"]["record"]
        plan = proposal(db, site, grant, action, args["input"], project_record=record)
        effect = plan["effect"]
        if effect.get("no_change"):
            return dict(state="no_change", **effect)
        if not grant.has("actions", action) or not grant.has(
            "actions", "get_operation"
        ):
            return dict(state="blocked", code="read_only", **effect)
        approval = "approved"
        try:
            grant.approved(action, dict(plan, **args["input"]))
        except Refusal as failure:
            if failure.code != "approval_required":
                raise
            approval = "pending"
        key = new("plan")
        if registration:
            # A plain publish must never consume a first-launch plan.
            plan.update(action="register_and_publish", registration=registration)
            effect = dict(effect, registration=record)
        db.put("plan", key, dict(plan, expires_at=now() + 300000, plan_ref=key))
        return dict(
            state="ready",
            plan_ref=key,
            expires_in_seconds=300,
            approval=approval,
            **effect,
        )
    except Refusal as failure:
        return dict(state="blocked", code=failure.code, **failure.details)


def recheck(db, site, grant, plan):
    require(plan["actor"] == grant.actor, "denied")
    grant.approved(plan["action"], dict(plan, **plan["args"]))
    updated = proposal(db, site, grant, plan["action"], plan["args"])
    require(
        updated["effect"]["fingerprint"] == plan["effect"]["fingerprint"], "stale_plan"
    )
