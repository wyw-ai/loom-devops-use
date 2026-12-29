"""Project immutable package locks and Registry receipts into the application lifecycle."""

import re
from collections import defaultdict

from manager.state import now
from sdk.contract import Refusal, digest, require

INDEX = "package_release"
MIGRATION = "registry-release-index"


def release_id(registry, row):
    return "pkg-" + digest(
        [registry, row["kind"], row["application"], row.get("publisher"), row["version"], row["commit"]]
    )


def receipt_matches(row):
    receipt = row.get("receipt")
    return (
        isinstance(receipt, dict)
        and receipt.get("name") == row["application"]
        and receipt.get("source")
        and receipt.get("deprecated") is False
        and all(
            key in row and row[key] == receipt.get(key)
            for key in ("kind", "version", "publisher", "platform", "arch", "sha256", "size_bytes")
        )
    )


def _build_id(rid, row):
    return "pkg-build-" + digest(
        [rid, row.get("builder_repository"), row.get("builder"), row.get("run_id")]
    )


def _versions(registry, rows):
    groups = {}
    for row in rows:
        require(
            all(
                isinstance(row.get(k), str) and row[k]
                for k in ("kind", "application", "version", "sha256", "commit")
            ),
            "invalid_registry_record",
        )
        rid = release_id(registry, row)
        app, revision, sha = row["application"], row["version"], row["sha256"]
        created = row.get("created", 0)
        group = groups.setdefault(
            rid,
            dict(
                release_id=rid,
                application=app,
                registry=registry,
                package_kind=row["kind"],
                publisher=row.get("publisher"),
                revision=revision,
                commit=row["commit"],
                repository=row.get("repository"),
                created=created,
                artifacts=[],
                delivery=["registry"],
                used_by=[],
                dependencies=[],
                recommended=True,
                can_withdraw=True,
                missing_platforms=list(row.get("required_platforms", [])),
            ),
        )
        group["created"] = max(created, group["created"])
        require(group["repository"] == row.get("repository"), "release_output_conflict")
        group["recommended"] &= bool(row.get("recommended"))
        group["can_withdraw"] &= bool(row.get("can_withdraw"))
        platform, arch = row.get("platform", ""), row.get("arch", "")
        if platform in group["missing_platforms"]:
            group["missing_platforms"].remove(platform)
        verified = bool(
            row.get("verified")
            and re.fullmatch("[a-f0-9]{64}", sha)
            and re.fullmatch("[a-f0-9]{40}", row["commit"])
            and row.get("publisher")
            and platform
            and arch
            and row.get("size_bytes", 0) > 0
        )
        if row.get("receipt") is not None:
            require(receipt_matches(row), "release_output_conflict")
        artifact = dict(
            artifact_id="pkg-artifact-" + digest([rid, platform, arch, sha]),
            build_id=_build_id(rid, row),
            release_id=rid,
            application=app,
            revision=revision,
            name=f"{app}-{revision}-{platform}-{arch}.zip",
            kind="bundle" if row["kind"] == "bundle" else "oiapp",
            backend="registry",
            platform=platform,
            arch=arch,
            sha256=sha,
            size=row.get("size_bytes"),
            target="registry",
            registry=registry,
            available=verified,
            commit=row["commit"],
            verified=verified,
            used_by=[],
            published=bool(row.get("published")),
            withdrawn=bool(row.get("withdrawn")),
        )
        for k in (
            "run_id",
            "builder",
            "builder_repository",
            "derived_from",
            "trigger_sha256",
            "receipt",
            "operation_id",
        ):
            if row.get(k) is not None:
                artifact[k] = row[k]
        group["artifacts"].append(artifact)
        for pin in row.get("packages", []):
            group["dependencies"].append(
                dict(
                    application=pin["name"],
                    revision=pin["version"],
                    publisher=pin["publisher"],
                    sha256=pin["sha256"],
                    platform=platform,
                    arch=arch,
                )
            )
    for group in groups.values():
        items = group["artifacts"]
        items.sort(key=lambda a: (a["platform"], a["arch"]))
        group["dependencies"].sort(key=lambda d: (d["application"], d["platform"], d["arch"]))
        require(len({_platform(a) for a in items}) == len(items), "release_output_conflict")
        if not all(a["verified"] for a in items):
            _unverified(group)
        elif not all(a["published"] for a in items):
            group.update(state="candidate", recommended=False, can_withdraw=False)
        elif group["missing_platforms"]:
            _unverified(group)
        else:
            group["state"] = "retired" if all(a["withdrawn"] for a in items) else "ready"
    return groups


def _unverified(group, code=None):
    group.update(state="unverified", recommended=False, can_withdraw=False)
    if code:
        group["code"] = code
    for a in group["artifacts"]:
        a["verified"] = False
        a["available"] = False


def _platform(item):
    return item["platform"], item["arch"]


def _merge(old, group, *, history=False):
    """Preserve the first immutable evidence. Only add facts missing from older receipts."""
    if not old:
        return
    if old.get("repository"):
        require(group.get("repository") in (None, old["repository"]), "release_output_conflict")
        group["repository"] = old["repository"]
    if old.get("created"):
        group["created"] = old["created"]
    prior = {_platform(a): a for a in old["artifacts"]}
    for item in group["artifacts"]:
        coordinate = _platform(item)
        saved = prior.pop(coordinate, None)
        if not saved:
            continue
        for key in (
            "sha256",
            "size",
            "run_id",
            "builder",
            "builder_repository",
            "trigger_sha256",
            "derived_from",
            "receipt",
        ):
            if saved.get(key) is not None:
                require(item.get(key) in (None, saved[key]), "release_output_conflict")
                item[key] = saved[key]
        item["build_id"] = _build_id(group["release_id"], item)
        require(not saved["published"] or item["published"], "incomplete_registry_snapshot")
        if "operation_id" in saved:
            item.setdefault("operation_id", saved["operation_id"])
        previous = [d for d in old["dependencies"] if _platform(d) == coordinate]
        current = [d for d in group["dependencies"] if _platform(d) == coordinate]
        require(not previous or previous == current, "release_output_conflict")
    # Separate historical operations may have delivered disjoint platforms.
    # A partial inventory, however, must never replace the previous complete set.
    if prior:
        require(history, "incomplete_registry_snapshot")
        group["artifacts"].extend(prior.values())
        group["dependencies"].extend(d for d in old["dependencies"] if _platform(d) in prior)
        group["artifacts"].sort(key=_platform)
        group["dependencies"].sort(key=lambda d: (d["application"], d["platform"], d["arch"]))
        if not all(a["verified"] for a in group["artifacts"]):
            _unverified(group)


def record(db, op):
    if op["status"] != "succeeded":
        return
    rows = [
        dict(
            r,
            created=op.get("finished", op.get("created", 0)),
            published=True,
            operation_id=op["operation_id"],
            verified=bool(r.get("receipt")),
        )
        for r in op["items"]
    ]
    for rid, group in _versions(op["registry"], rows).items():
        _merge(db.get(INDEX, rid, False), group, history=True)
        db.put(INDEX, rid, group)


def _migrate_header(registry, header, intent):
    witness = next((r for r in header["items"] if r["application"] == header["application"]), {})
    for key in ("publisher", "kind"):
        if key not in header and key in witness:
            header[key] = witness[key]
    header.update(target="registry", intent=intent, release_id=release_id(registry, header))


def migrate(db):
    """Import historical successful receipts once. Unknown metadata stays unverified."""
    with db.atomic():
        if db.get("migration", MIGRATION, False):
            return
        for op in reversed(list(db.all("distribution_operation").values())):
            if "target" not in op:
                _migrate_header(op["registry"], op, op["action"])
                db.put("distribution_operation", op["operation_id"], op)
            record(db, op)
        for key, plan in db.all("distribution_plan").items():
            summary = plan["summary"]
            if "target" not in summary:
                _migrate_header(plan["registry"], summary, "distribute")
                db.put("distribution_plan", key, plan)
        db.put("migration", MIGRATION, dict(completed=now()))


def _stored(db, registry, packages):
    return {
        rid: group
        for rid, group in db.all(INDEX).items()
        if group["registry"] == registry and group["package_kind"] + "/" + group["application"] in packages
    }


def _refresh(db, registry, cfg, packages):
    from manager import distribution

    # Compare complete snapshots instead of wall clocks. A concurrent publish
    # can finish within the same millisecond, or on a manager with clock skew.
    before = _stored(db, registry, packages)
    missing = "incomplete_registry_snapshot"
    try:
        inventory = distribution.remote(cfg, "versions", packages=sorted(packages))
        require(
            isinstance(inventory, dict) and isinstance(inventory.get("items"), list),
            "invalid_registry_record",
        )
        fresh = _versions(registry, [r for r in inventory["items"] if distribution.identity(r) in packages])
    except Refusal as exc:
        if exc.code == "denied":
            raise
        missing = exc.code
        fresh = {}
    except (KeyError, TypeError, AttributeError, ValueError):
        missing = "invalid_registry_record"
        fresh = {}
    result = []
    with db.atomic():
        # During a staged self-upgrade, inventory reads must not populate an
        # index that has yet to be seeded with the site's original receipts.
        migrated = db.get("migration", MIGRATION, False)
        existing = _stored(db, registry, packages)
        for rid, old in existing.items():
            if rid not in fresh:
                if old == before.get(rid):
                    _unverified(old, missing)
                result.append(old)
        for rid, group in fresh.items():
            old = existing.get(rid)
            if old and old != before.get(rid):
                result.append(old)
                continue
            try:
                _merge(old, group)
            except Refusal as exc:
                _unverified(old, exc.code)
                result.append(old)
                continue
            if migrated and group != old and (not old or group["state"] != "unverified"):
                db.put(INDEX, rid, group)
            result.append(group)
    return result


def read(db, site, grant, application=None):
    from manager import distribution

    result = []
    for registry, cfg in distribution.scope(site, grant).items():
        packages = {p for p in cfg["packages"] if not application or p.split("/", 1)[1] == application}
        if not packages:
            continue
        if any(p.startswith("app/") for p in packages):
            packages.update(p for p in cfg["packages"] if p.startswith("bundle/"))
        groups = _refresh(db, registry, cfg, packages)
        consumers = defaultdict(set)
        for group in groups:
            group["can_withdraw"] &= distribution.allowed(grant) and "pin" not in cfg
            group["dependencies"] = [
                d for d in group["dependencies"] if "app/" + d["application"] in cfg["packages"]
            ]
            for d in group["dependencies"]:
                pin = (d["application"], d["publisher"], d["revision"], d["platform"], d["arch"], d["sha256"])
                consumers[pin].add(group["application"] + "@" + group["revision"])
        for group in groups:
            if application and group["application"] != application:
                continue
            for a in group["artifacts"]:
                pin = (a["application"], group["publisher"], a["revision"], a["platform"], a["arch"], a["sha256"])
                a["used_by"] = sorted(consumers[pin]) if a["kind"] == "oiapp" else []
            group["used_by"] = sorted({name for a in group["artifacts"] for name in a["used_by"]})
            result.append(group)
    return sorted(result, key=lambda g: (g["created"], g["release_id"]), reverse=True)
