"""Immutable output inventory. Execution and publication never share a mutable version."""

import os
import re
from collections import defaultdict

from manager import builds, package_versions, sources
from manager.state import Grant, now, page
from sdk.contract import digest, fields, label, require

VIEWS = ("artifacts", "releases", "dependencies", "deliveries")
MIGRATION = "release-outputs-v1"


def _outputs(rid, release):
    definition = release.get("spec", {}).get("document", {}).get("artifacts", {})
    files = {f["name"]: f for f in release.get("files", [])}
    raw = release.get("artifacts", {})
    require(
        len(files) == len(release.get("files", []))
        and (not files or raw == {n: f["sha256"] for n, f in files.items()}),
        "release_output_conflict",
    )
    for name, value in sorted(raw.items()):
        item = files.get(name)
        origin = release.get("origin") or {}
        info = definition.get(name, {})
        sha = value.removeprefix("sha256:") if isinstance(value, str) else ""
        verified = bool(re.fullmatch(r"[0-9a-f]{64}", sha))
        if item:
            kind, backend = "file", "site"
            platform = release["package"]["platform"]
            require(
                verified and type(item.get("size")) is int and item["size"] >= 0, "release_output_conflict"
            )
        else:
            kind = info.get("kind") or ("image" if str(value).startswith("sha256:") else "native")
            backend = "docker" if kind == "image" else "executor"
            platform = info.get("platform") or origin.get("platform")
        yield dict(
            artifact_id="out-" + digest([rid, name]),
            name=name,
            kind=kind,
            platform=platform,
            backend=backend,
            verified=verified,
            sha256=sha if verified else None,
            size=item["size"] if item else None,
        )


def index(db, rid, release):
    """The executor contract is sealed. Pruning and restoration can only change availability."""
    outputs = dict(
        release_id=rid,
        application=release.get("project"),
        revision=release.get("revision"),
        manifest_digest=digest({key: value for key, value in release.items() if key != "pruned"}),
        items=list(_outputs(rid, release)),
    )
    old = db.get("release_outputs", rid, False)
    require(old is None or old == outputs, "release_output_conflict")
    if old is None:
        db.put("release_outputs", rid, outputs)
    return outputs["items"]


def _self_switch(db):
    if not os.getenv("LOOM_CLUSTER_NODES"):
        return None
    for op in db.pending().values():
        roll = op.get("rollout", {})
        if (op["status"] == "running" and roll.get("verb") == "switch" and roll.get("baseline")
                and op.get("deployment") and op["deployment"] == db.base_site().get("self_deployment_ref")):
            return op
    return None


def _snapshot(db, operation_id):
    # The external freeze also covers old processes, which cannot see the new
    # marker. Detect their late writes before retiring any of their records.
    require(not db.store_pending() and not any(
        key != operation_id and op["status"] in ("queued", "running")
        for key, op in db.pending().items()
    ), "migration_busy")
    deliveries = db.all("distribution_operation")
    require(all(op["status"] in ("succeeded", "failed") for op in deliveries.values()), "migration_busy")
    return digest([db.all("file_share"), db.all("download_binding"), db.all("release"),
                   db.all("release_outputs"), deliveries, db.all("distribution_plan")])


def _complete(db, counts):
    db.db.execute(
        "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind='file_share'", (db.site_id,)
    )
    # Historical deliveries remain searchable without emitting any new operation events.
    db.db.execute(
        """UPDATE loom_devops.documents SET data=(data::jsonb || jsonb_build_object(
        'target','download','action',CASE data->>'action' WHEN 'share_artifact'
        THEN 'distribute' ELSE 'withdraw' END))::json WHERE site_id=%s AND kind='operation'
        AND data->>'action' IN ('share_artifact','unshare_artifact')""",
        (db.site_id,),
    )
    package_versions.migrate(db)
    db.put("migration", MIGRATION, dict(counts, completed=now()))


def finish_switch(db, op):
    """Called inside the coordinator's commit transaction after the final pair check."""
    from manager import fabric

    marker = db.get("migration", MIGRATION)
    pending = marker.pop("staged", None)
    if not pending:
        return
    roll = op["rollout"]
    require(db.in_transaction and pending["operation_id"] == op["operation_id"]
            and pending["artifact"] == roll["artifact"] and roll["verb"] == "switch"
            and not roll["remaining"] and not roll.get("verify_pair")
            and sorted(roll["done"]) == sorted(fabric.nodes()), "migration_switch_mismatch")
    require(_snapshot(db, op["operation_id"]) == pending["snapshot"], "migration_changed")
    _complete(db, marker)


def migrate(db):
    if db.get("migration", MIGRATION, False):
        return
    with db.atomic():
        if db.get("migration", MIGRATION, False):
            return
        shares = db.all("file_share")
        releases = db.all("release")
        count = 0
        for rid, rel in releases.items():
            for item in index(db, rid, rel):
                count += 1
                if item["kind"] != "file":
                    continue
                key = builds.file_id(rid, item["name"])
                link = shares.pop(key, None)
                if link is not None:
                    require(not (link["published"] and rel.get("pruned")), "orphan_public_download")
                    db.put(
                        "download_binding",
                        key,
                        dict(link, release_id=rid, name=item["name"], sha256=item["sha256"]),
                    )
        require(not shares, "orphan_download_binding")
        counts = dict(releases=len(releases), outputs=count)
        switch = _self_switch(db)
        if not switch:
            return _complete(db, counts)
        # A candidate opens the journal before it is selected. Validate Registry
        # history now, but leave all legacy records intact if it never takes over.
        oid = switch["operation_id"]
        pending = dict(operation_id=oid, artifact=switch["rollout"]["artifact"], snapshot=_snapshot(db, oid))
        with db.db.transaction(force_rollback=True):
            package_versions.migrate(db)
        db.put("migration", MIGRATION, dict(counts, staged=pending))


def _dependencies(origin):
    deps = origin.get("dependencies") or []
    if isinstance(deps, dict):
        deps = [dict(repository=k, commit=v) for k, v in deps.items()]
    return [
        dict(
            application=d.get("application") or d.get("repository") or d.get("name"),
            revision=d.get("revision") or d.get("commit") or d.get("version"),
            sha256=d.get("sha256"),
        )
        for d in deps
        if isinstance(d, dict)
    ]


def _local(db, site, grant, app):
    if not grant.has("actions", "history"):
        return
    consumers = defaultdict(set)
    runtime = defaultdict(list)
    deployments = db.all("deployment")
    for key, dep in deployments.items():
        if dep.get("state") != "removed" and grant.sees(dep):
            consumers[dep.get("release_id")].add(key)
            consumers[dep.get("previous")].add(key + " (回滚)")
            for name, binding in dep.get("bindings", {}).items():
                ref = binding.get("ref")
                provider = binding.get("provider")
                if not ref:
                    continue
                if provider:
                    if (
                        provider not in deployments
                        or not grant.sees(deployments[provider])
                        or not grant.has("resources", ref)
                        or not grant.has("allocations", ref)
                    ):
                        continue
                elif binding.get("mode") == "shared":
                    if ref not in deployments or not grant.sees(deployments[ref]):
                        continue
                elif not grant.has("resources", ref):
                    continue
                runtime[dep.get("release_id")].append(
                    dict(deployment=key, environment=dep.get("environment"), name=name, ref=ref)
                )
    for key, backup in db.all("backup").items():
        if grant.sees(backup):
            consumers[backup.get("release_id")].add("备份 " + key)
    operations = defaultdict(list)
    for job in builds._history(db, grant, app):
        if job.get("release_id"):
            operations[job["release_id"]].append(job["operation_id"])
    links = db.all("download_binding")
    indexes = db.all("release_outputs")
    for rid, rel in db.all("release").items():
        if (
            app
            and rel.get("project") != app
            or not rel.get("source")
            or not builds._access(grant, rel, history=True)
        ):
            continue
        origin = sources.select(rel.get("origin") or {}, sources.ORIGIN)
        uses = sorted(consumers[rid])
        info = dict(
            application=rel["project"],
            revision=rel["revision"],
            release_id=rid,
            commit=origin.get("commit"),
        )
        target = "download" if rel.get("package") else "deployment"
        files = (
            {f["name"]: f for f in builds.files(db, site, rid, rel, links)} if not rel.get("pruned") else {}
        )
        items = []
        for output in indexes[rid]["items"]:
            row = dict(
                output,
                **info,
                target=target,
                used_by=uses,
                published=False,
                build_id=operations[rid][-1] if operations[rid] else None,
                build_ids=operations[rid],
                available=not rel.get("pruned"),
            )
            file = files.get(row["name"])
            if file:
                row.update(
                    download_url=file["url"],
                    published=file["published"],
                    withdrawn=file["withdrawn"],
                    can_share=builds.can_share(grant, rel),
                )
                if file["published"]:
                    row.update(public_url=file["public_url"], used_by=uses + ["下载中心"])
            items.append(row)
        verified = items and all(i["verified"] for i in items)
        state = "retired" if rel.get("pruned") else "ready" if verified else "unverified"
        yield dict(
            info,
            origin=origin,
            created=rel.get("created", 0),
            artifacts=items,
            state=state,
            delivery=[target],
            used_by=sorted({u for a in items for u in a["used_by"]}),
            dependencies=_dependencies(origin),
            runtime_dependencies=runtime[rid],
            build_ids=operations[rid],
        )


def package_builds(db, site, grant, app):
    for release in package_versions.read(db, site, grant, app):
        groups = defaultdict(list)
        for item in release["artifacts"]:
            groups[item["build_id"]].append(item)
        for key, outputs in groups.items():
            yield dict(
                operation_id=key,
                application=release["application"],
                revision=release["revision"],
                commit=release["commit"],
                package_kind=release["package_kind"],
                target="registry",
                release_id=release["release_id"],
                artifacts=outputs,
                created=release["created"],
                status="succeeded" if all(o["verified"] for o in outputs) else "unverified",
            )


def _deliveries(db, grant, visible):
    for key, op in db.all("operation").items():
        if (
            op.get("target") != "download"
            or op.get("release_id") not in visible
            or not grant.sees(op)
            or op.get("actor") != grant.actor
            and not builds._audit(grant, "build_history")
        ):
            continue
        yield dict(
            operation_id=key,
            application=op["project"],
            release_id=op["release_id"],
            target="download",
            intent=op["action"],
            name=op["name"],
            sha256=op["sha256"],
            artifact_id="out-" + digest([op["release_id"], op["name"]]),
            status=op["status"],
            created=op["created"],
        )


def storage(items):
    seen = set()
    stores = {}
    for item in items:
        if not item.get("available", True):
            continue
        backend = item["backend"]
        key = (backend, item.get("registry"), item.get("sha256") or item["artifact_id"])
        if key in seen:
            continue
        seen.add(key)
        row = stores.setdefault(backend, dict(backend=backend, count=0, bytes=0, unknown_size=0))
        row["count"] += 1
        if item.get("size") is None:
            row["unknown_size"] += 1
        else:
            row["bytes"] += item["size"]
    return dict(
        artifacts=len(seen),
        bytes=sum(v["bytes"] for v in stores.values()),
        unknown_size=sum(v["unknown_size"] for v in stores.values()),
        backends=list(stores.values()),
    )


def inspect(db, actor, args):
    fields(args, "view", "application target release_id artifact_id query limit cursor")
    app = label(args["application"]) if "application" in args else None
    view, target = args["view"], args.get("target")
    require(target in (None, "registry", "download", "deployment"))
    require(
        type(args.get("limit", 10)) is int
        and 1 <= args.get("limit", 10) <= 50
        and isinstance(args.get("cursor", ""), str)
        and isinstance(args.get("query", ""), str)
    )
    rid = label(args["release_id"]) if "release_id" in args else None
    aid = label(args["artifact_id"]) if "artifact_id" in args else None
    site = db.site()
    grant = Grant(site, actor)
    local_visible = grant.has("actions", "status")
    require(local_visible or grant.has("actions", "distribution_read"), "denied")
    packages = []
    if target in (None, "registry") and view != "deliveries":
        packages = package_versions.read(db, site, grant, app)
        for r in packages:
            if r.get("recommended") and r.get("can_withdraw"):
                r["withdraw"] = dict(
                    intent="withdraw",
                    target="registry",
                    application=r["application"],
                    release_id=r["release_id"],
                    registry=r["registry"],
                )
            for item in r["artifacts"]:
                item.update(target="registry", registry=r["registry"])
    with db.atomic():
        require(site == db.site(), "stale_option")
        local = [] if not local_visible or target == "registry" else list(_local(db, site, grant, app))
        releases = [
            r
            for r in local + packages
            if (not target or target in r["delivery"])
            and (not rid or rid == r["release_id"])
            and (not aid or any(aid == a["artifact_id"] for a in r["artifacts"]))
        ]
        releases.sort(key=lambda r: (r.get("created") or 0, r["release_id"]), reverse=True)
        items = [a for r in releases for a in r["artifacts"] if not aid or aid == a["artifact_id"]]
        rows = releases
        if view == "artifacts":
            rows = items
        elif view == "dependencies":
            rows = [r for r in releases if r["dependencies"] or r["used_by"]]
        elif view == "deliveries":
            rows = [
                d
                for d in _deliveries(db, grant, {r["release_id"] for r in releases})
                if not aid or aid == d["artifact_id"]
            ]
    query = args.get("query", "").strip().casefold()
    if query:
        rows = [r for r in rows if query in str(r).casefold()]
    return dict(
        page(rows, actor, args),
        total=len(rows),
        storage=storage(items),
        can_share=grant.has("actions", "share_artifact"),
    )
