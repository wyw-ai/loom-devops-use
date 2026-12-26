"""Adopt a pre-authorized Docker Manager without creating another identity.

The trusted host supplies a private installation profile. Model arguments only
reference the approved fingerprint. No remote paths, scripts or commands.
"""
from contextlib import closing
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import secrets
import uuid
from zipfile import ZipFile

from host import adoption_backup as backup
from host import catalog, feeds, main, native
from host.adoption_docker import Docker, health, wait
from manager import fabric
from manager.state import Grant, Store
from sdk.contract import Refusal, digest, label, require
from start import lock, save


def check_upstream(source):
    require(isinstance(source, dict)
            and source.get("kind") == "github_release" and source.get("manager") is True
            and source.get("artifact") == "manager.zip" and source.get("ref") == "main"
            and re.fullmatch(r"https://github.com/[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+",
                             source.get("repository", ""))
            and set(source) <= {"kind", "manager", "repository", "artifact", "ref", "inbox", "pin",
                                "github_service", "build_provider"},
            "manager_source_required")
    if "github_service" in source or "build_provider" in source:
        require("inbox" not in source and "github_service" in source
                and source.get("build_provider","devops") in ("devops", "github_actions")
                and source["repository"] == "https://github.com/wyw-ai/loom-devops-use",
                "manager_source_required")
        label(source["github_service"])
    if "inbox" in source:
        require("," not in source["inbox"], "invalid_path")
        feeds.checked_dir(source["inbox"])
    if "pin" in source:
        require(re.fullmatch("[0-9a-f]{40}", source["pin"]), "bad_source_revision")


def _paths(profile):
    for name in ("project", "container", "actor", "version"):
        label(profile[name])
    require(re.fullmatch("[a-z0-9][a-z0-9_-]*", profile["project"])
            and re.fullmatch("sha256:[a-f0-9]{64}", profile.get("runtime_image", "")),
            "runtime_image_required")
    site = Path(profile["site"])
    home = Path(profile["home"])
    require(all(p.is_absolute() and p.resolve() == p and "," not in str(p) for p in (site, home))
            and site.is_dir() and home.parent.is_dir() and not home.is_relative_to(site)
            and not site.is_relative_to(home) and len(os.fsencode(home / "feeds.sock")) < 105,
            "invalid_adoption_root")
    for name in ("site.id", "site.json"):
        path = site / name
        require(path.is_file() and not path.is_symlink(), "identity_missing")
    require(not home.exists(), "adoption_home_in_use")
    ports = [profile["port"], *profile["ports"]]
    nodes = fabric.nodes(configured=profile.get("nodes", ["a", "b"]))
    require(isinstance(nodes, list) and len(ports) == len(nodes)+1
            and all(type(port) is int and 1024 <= port <= 65535 for port in ports)
            and len(ports) == len(set(ports)), "invalid_manager_ports")
    return site, home


def _package(profile):
    path = Path(profile["package"])
    data = feeds.file_bytes(path, main.LIMIT)
    require(hashlib.sha256(data).hexdigest() == profile["sha256"], "package_digest_mismatch")
    main.validate_archive(data)
    with ZipFile(BytesIO(data)) as archive:
        require({"executor/remote.py", "manager/fabric.py", "manager/cluster.py"}
                <= set(archive.namelist()), "cluster_runtime_required")
    return data


def _open(site):
    identity = uuid.UUID((site / "site.id").read_text("ascii").strip())
    # Passing the exact expected UUID disables Store's fresh-install path.
    return Store(site, _site=identity)


def _baseline(db, profile, engine):
    old = db.base_site()
    require(not old.get("source_socket"), "source_socket_conflict")
    for table, check in (("coordinator", "expires_at>clock_timestamp()"),
                         ("executor_members", "seen_at>clock_timestamp()-interval '4 seconds'"),
                         ("dispatch", "settled_at IS NULL")):
        if db.db.execute("SELECT to_regclass(%s)", ("loom_devops." + table,)).fetchone()[0]:
            busy = db.db.execute(f"SELECT 1 FROM loom_devops.{table} WHERE site_id=%s AND {check} LIMIT 1",
                                 (db.site_id,)).fetchone()
            require(not busy, "cluster_in_use")
    candidate = native.prepare(db, engine.home, profile["actor"], profile["bindings"],
                               configured=engine.nodes)
    actor = profile["actor"]
    require(old["grants"][actor] == candidate["grants"][actor]
            or profile.get("register_self_for") == actor, "self_grant_required")
    grant = Grant(candidate, profile["actor"])
    for action in ("publish", "save_project"):
        grant.approved(action, {})
    for action in ("get_operation", "check_updates"):
        grant.check(action, {})
    names = {item.get("token_env") for item in old["grants"].values()}
    allowed = set(profile.get("grant_env", []))
    for name in names:
        require(isinstance(name, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,126}", name)
                and not name.startswith(("DOCKER_", "COMPOSE_", "LD_"))
                and name not in ("LOOM_DEVOPS_DATABASE_URL", "LOOM_BUS_REDIS")
                and (name.startswith("LOOM_DEVOPS_") or name in allowed)
                and len(os.getenv(name, "")) >= 24, "grant_environment_required")
    engine.grants = names
    return digest([str(db.site_id), old, db.all("deployment"), db.all("project"), db.all("release")])


def _check(profile, db, engine):
    require(profile.get("allow_management_pause") is True, "management_window_required")
    check_upstream(profile.get("upstream"))
    require(os.getenv("LOOM_RESTORE_DATABASE_URL"), "restore_database_required")
    require(os.getenv("LOOM_BUS_REDIS"), "bus_redis_required")
    _package(profile)
    with db.db.transaction():
        db.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        baseline = _baseline(db, profile, engine)
    # The endpoint and grant bindings are part of the approved plan. Never
    # persist connection strings, token values or a separate credential hash.
    names = sorted(engine.grants | {"LOOM_DEVOPS_DATABASE_URL", "LOOM_RESTORE_DATABASE_URL", "LOOM_BUS_REDIS"})
    return digest([profile, baseline, engine.observe(), [os.getenv(k) for k in names]])


def _code(exc):
    return exc.code if isinstance(exc, Refusal) else "adoption_check_failed"


def preview(config):
    """Read-only, including when the original installation is absent or broken."""
    try:
        site, _ = _paths(config)
        with closing(_open(site)) as db:
            fingerprint = _check(config, db, Docker(config))
        return dict(state="ready", code="ok", fingerprint=fingerprint,
                    management_pause=True, replicas=len(config["ports"]))
    except Exception as exc:
        return dict(state="blocked", code=_code(exc))


def _stage(profile, engine):
    revision, proof, body, sequence = feeds.artifact(profile["upstream"])
    require(proof["sha256"] == profile["sha256"] and body == _package(profile), "source_changed")
    save(engine.home / "upstream.json", profile["upstream"])
    save(engine.home / "origin.json", dict(origin=proof, **({"sequence": sequence} if sequence else {})))
    save(engine.home / "bus.token", secrets.token_hex(32))
    return revision, body


def _pairs_ready(db, nodes, artifact):
    rows = fabric.members(db, configured=nodes)
    return (sum("epoch" in row for row in rows) == 1
            and all(row.get(role) == dict(ready=True, artifact=artifact)
                    for row in rows for role in ("manager", "executor")))


def _activate(db, engine, data, revision, mark):
    p = engine.profile
    artifact = p["sha256"]
    mark("staging")
    setup = engine.run("adopt-with-feed", p["actor"], revision,
                       *(f"{name}={nodes}" for name, nodes in p["bindings"].items()), data=data)
    require(setup.get("site") == str(db.site_id) and setup.get("artifact") == artifact,
            "adoption_receipt_invalid")
    mark("starting_pairs")
    engine.run("feeds")
    wait(lambda: (engine.home / "feeds.sock").is_socket(), 10, "importer_unavailable")
    for node, port in zip(engine.nodes, p["ports"], strict=True):
        engine.run("serve", port=port, node=node)
        engine.run("executor", node=node)
    wait(lambda: all(health(port) == artifact for port in p["ports"]), 45, "candidate_unavailable")
    wait(lambda: set(engine.nodes) == fabric.live_executors(db, engine.nodes), 30, "executor_missing")
    require(not db.pending(), "legacy_operation_unresolved")
    mark("activating")
    initial = engine.run("activate")["operation_id"]
    require(initial, "activation_receipt_invalid")

    def committed():
        op = db.get("operation", initial)
        require(op["status"] in ("queued", "running", "succeeded"), "activation_failed")
        return op["status"] == "succeeded"

    wait(committed, 120, "activation_unconfirmed")
    wait(lambda: _pairs_ready(db, engine.nodes, artifact), 20, "cluster_unverified")
    deployment = db.get("deployment", catalog.DEPLOYMENT)
    require(deployment["state"] == "running" and deployment["health"] == "healthy"
            and db.get("release", deployment["release_id"])["artifacts"]["manager"] == artifact,
            "self_release_unverified")
    mark("switching_entry")
    engine.run("edge", port=p["port"])
    wait(lambda: health(p["port"]) == artifact, 20, "entry_unverified")
    return dict(state="succeeded", code="adopted", release_id=deployment["release_id"],
                operation_id=initial, replicas=len(engine.nodes))


def _handoff(db, engine, fingerprint, operation_id, progress):
    p, home = engine.profile, engine.home
    # Two policies may accidentally choose different new home directories for
    # the same old installation. This session lock covers the entire handoff.
    require(db.db.execute("SELECT pg_try_advisory_lock(%s::bigint)",
                          db._lock_key("adoption")).fetchone()[0], "adoption_in_progress")
    require(_check(p, db, engine) == fingerprint, "stale_plan")
    engine.tag = digest([str(db.site_id), operation_id])[:24]
    recovery = home.parent / ("recovery-" + engine.tag)
    recovery.mkdir(mode=0o700)
    home.mkdir(mode=0o700)
    folder = recovery / "backup"
    phase = None

    def mark(step):
        nonlocal phase
        phase = step
        save(recovery / "handover.json", dict(operation=operation_id, fingerprint=fingerprint,
                                              phase=phase, legacy=engine.old["id"],
                                              restart=engine.old["restart"], created=engine.created))
        progress(step)

    try:
        mark("verifying_source")
        revision, data = _stage(p, engine)
        mark("verifying_backup")
        backup.snapshot(db, folder)
        engine.backup = folder
        trial = engine.run("rehearse", p["actor"], revision,
                           *(f"{k}={v}" for k,v in p["bindings"].items()), data=data)
        require(trial.get("state") == "verified" and trial.get("artifact") == p["sha256"],
                "restore_unverified")
        mark("draining")
        require(_check(p, db, engine) == fingerprint and backup.unchanged(db, folder), "stale_plan")
    except Exception:
        home.rename(recovery / "staging")
        raise
    try:
        engine.stop_old()
        with db.leader():
            require(not db.pending() and backup.unchanged(db, folder), "legacy_state_changed")
            result = _activate(db, engine, data, revision, mark)
        mark("committed")
        return result
    except Exception as error:
        # A CLI timeout or a crash while committing may leave a live writer.
        # Never re-enable the legacy executor against an unknown operation.
        if (db.db.closed or _code(error) == "docker_timeout"
                or phase in ("activating", "switching_entry", "committed")):
            return dict(state="unknown", code="handover_reconcile_required")
        try:
            if phase == "draining" and not engine.stop_requested:
                home.rename(recovery / "staging")
                return dict(state="failed", code=_code(error))
            engine.undo()
            if phase in ("staging", "starting_pairs"):
                require(not (home / "enabled").exists(), "active_generation")
                original = folder / "state" / "site.json"
                save(db.path / "site.json", original.read_text("utf8"))
            engine.start_old()
            home.rename(recovery / "staging")
            mark("restored")
            return dict(state="failed", code=_code(error), recovery="restored")
        except Exception:
            return dict(state="unknown", code="recovery_required")


def apply(config, fingerprint, operation_id, *, progress=lambda step: None):
    """Execute in the host's durable worker. Never implicitly retry an uncertain handoff."""
    try:
        site, home = _paths(config)
        label(operation_id)
        with lock(home.parent / ("." + home.name + ".adopt.lock")), closing(_open(site)) as db:
            return _handoff(db, Docker(config), fingerprint, operation_id, progress)
    except Exception as exc:
        return dict(state="blocked", code=_code(exc))
