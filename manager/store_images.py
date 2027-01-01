"""Provision an internal Docker location from a catalog image, without arbitrary run flags.

A plan pins image identity and location. Only apply may fetch the pinned image,
create the isolated bridge, and materialize the generated deployment contract.
The usual Manager journal owns the resulting source, release, probes and rollback.
"""
import hashlib
import os
from pathlib import Path
import re
import secrets

from manager.options import Catalog
from manager.plan import deployment_ref
from manager.state import Grant
from providers import data_service, runtime
from sdk.contract import Refusal, compact, digest, label, loads, require
from sdk.manifest import snapshot


def _runtime(site, db, environment):
    env = site["environments"][environment]
    logical = (db.get("catalog", "github", False) or {}).get("environments", {}).get(environment, {})
    host = logical.get("host", environment)
    require(not logical.get("paused"), "admissions_paused")
    base = site["environments"].get(host, {})
    require(not base.get("offline") and not base.get("taken_over"), "environment_offline")
    declared = env.get("store_runtime", base.get("store_runtime"))
    docker = any(u.get("provider") == "docker" for slot in base.get("slots", {}).values()
                 for u in slot.get("units", {}).values())
    require(declared == "docker" or (declared is None and (docker or host in site.get("github", {}))),
            "store_image_host_required")
    ns = site.get("network", {}).get("namespace", "")
    require(isinstance(ns, str) and re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", ns)
            and len(ns) <= 36, "store_image_host_required")
    return ns


def _evidence(ref):
    try:
        line = runtime.docker("image", "inspect", "--format",
                              "{{.Id}} {{json .Config.ExposedPorts}}", ref, timeout=6)
    except Refusal as err:
        if err.code == "provider_offline":
            raise Refusal("store_image_host_required") from None
        return None, []
    pin, raw = line.split(" ", 1)
    require(re.fullmatch("sha256:[0-9a-f]{64}", pin), "bad_image")
    return pin, [int(p.split("/")[0]) for p in (loads(raw) or {}) if re.fullmatch("[0-9]{1,5}/tcp", p)]


def _remote(ref, name):
    # Docker resolves registry policy. Do not pull layers during preview.
    try:
        results = loads(runtime.docker("manifest", "inspect", "--verbose", ref, timeout=12))
        platform = runtime.docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}", timeout=5)
        for row in results if isinstance(results, list) else [results]:
            meta = row["Descriptor"]
            p = meta.get("platform", {})
            if p and platform != p.get("os", "") + "/" + p.get("architecture", ""):
                continue
            manifest = row.get("SchemaV2Manifest") or row.get("OCIManifest") or {}
            pin = manifest["config"]["digest"]
            if all(re.fullmatch("sha256:[0-9a-f]{64}", v) for v in (meta["digest"], pin)):
                return pin, name + "@" + meta["digest"]
    except (Refusal, ValueError, TypeError, KeyError):
        pass
    raise Refusal("store_image_pin_required")


def _check(db, site, actor, environment, step, info):
    grant = Grant(site, actor)
    app, src, ref = step["application"], step["source"], step["deployment"]
    scope = dict(environment=environment, project=app, deployment=ref)
    for action in ("status", "discover", "get_operation", "preflight"):
        grant.check(action, scope)
    grant.approved("publish", scope)
    grant.approved("save_project", scope)
    require(grant.has("sources", src), "denied")
    namespace = _runtime(site, db, environment)
    require(namespace == info["namespace"], "stale_plan")
    deployments = db.all("deployment")
    if step.get("placement", {}).get("strategy") == "new":
        require(ref not in deployments, "store_new_slot_required")
    else:
        require(not any(d["state"] != "removed" and d["environment"] == environment
                        and d["project"] == app for d in deployments.values()),
                "deployment_review_required")
    require(step["slot"] not in site["environments"][environment].get("slots", {}), "store_image_conflict")
    previous = site["sources"].get(src)
    model = db.get("project", app, False)
    if previous:
        require(previous.get("store_key") == info["key"] and previous["project"] == app
                and previous["store_image"] == info["image"] and previous["current"] == step["revision"]
                and (not model or model["source"] == src), "store_image_conflict")
    else:
        require(not model and not any(s["project"] == app for s in site["sources"].values()),
                "project_conflict")
    require(site.get("pins", {}).get(info["pin_key"], info["pin"]) == info["pin"], "image_changed")
    require(digest([previous, model]) == info["prior"], "stale_plan")
    return grant


def plan(catalog, environment, entry, step, context):
    site, db = catalog.site, catalog.db
    ns = _runtime(site, db, environment)
    key = entry["key"]
    source = entry["source"]
    image = source["image"]
    parsed = re.fullmatch(r"([a-z0-9]+(?:[._/-][a-z0-9]+)*)(?::([a-zA-Z0-9][a-zA-Z0-9_.-]{0,127})|@(sha256:[0-9a-f]{64}))", image)
    require(parsed and parsed[2] != "latest", "store_image_pin_required")
    name, tag, image_digest = parsed.groups()
    previous = site["sources"].get(step.get("source"), {})
    require(not previous or previous.get("store_key") == key, "store_binding_conflict")
    app = previous.get("project") or label(entry["id"])
    src = step.get("source") or "image-" + digest(key)[:20]
    slot = "store-" + digest([str(db.site_id), environment, key])[:16]
    if step.get("placement", {}).get("strategy") == "new":
        # Even a removed deployment can retain data. Pin an unused location
        # during preview and recheck that exact slot on apply, never reallocate.
        deployments = db.all("deployment")
        slots = site["environments"][environment].get("slots", {})
        index = 0
        while slot in slots or deployment_ref(environment, slot) in deployments:
            index += 1
            slot = "store-" + digest([str(db.site_id), environment, key, index])[:16]
    ref = deployment_ref(environment, slot)
    step.update(source=src, application=app, slot=slot, deployment=ref, image=image)
    grant = catalog.grant
    grant.approved("publish", dict(environment=environment, project=app, deployment=ref))
    grant.approved("save_project", dict(project=app))
    require(grant.has("sources", src), "denied")
    # Data adapters enforce their own supported versions, persistence layout and checks.
    engine = name if name in data_service.TAGS else None
    pin, ports = _evidence(image)
    fetch = None
    if not pin:
        pin, fetch = _remote(image, name)
    version = tag or image_digest.split(":")[1]
    if engine and image_digest:
        require(not fetch, "store_image_pin_required")
        field = {"postgres": "PG_VERSION=", "redis": "REDIS_VERSION="}[engine]
        metadata = loads(runtime.docker("image", "inspect", "--format", "{{json .Config.Env}}", pin))
        versions = [v[len(field):] for v in metadata if v.startswith(field)]
        require(len(versions) == 1, "unsupported_database_version")
        version = versions[0]
    revision = "image-" + pin[7:27]
    step["revision"] = revision
    if engine:
        doc = data_service.document(engine, app, version)
    else:
        port = source.get("port", ports[0] if len(ports) == 1 else None)
        require(type(port) is int and 0 < port <= 65535, "store_image_port_required")
        doc = dict(version=1, project=app,
                   artifacts=dict(server=dict(kind="image", source="offline", image=name, version=version)),
                   units=dict(server=dict(provider="docker", artifact="server")),
                   endpoints=dict(main=dict(unit="server", protocol="tcp", port=port, default=True)),
                   maintenance=dict(on_failure="rollback"))
    body = compact(doc) + "\n"
    step["_digest"] = digest({"deploy/deployment.yaml": [0, hashlib.sha256(body.encode()).hexdigest()]})
    info = dict(key=key, image=image, namespace=ns, pin=pin, pin_key=name+":"+version, fetch=fetch,
                network=ns + "-store-" + digest([str(db.site_id), ref])[:16],
                engine=engine, body=body, prior=digest([previous or None, db.get("project", app, False)]))
    _check(db, site, grant.actor, environment, step, info)
    planned = context.setdefault("projects", set())
    require(app not in planned, "store_binding_conflict")
    planned.add(app)
    step.update(state="install", _image=info, assembly=[],
                hint=f"固定镜像 {image}（{pin[7:19]}），在 {environment} 创建独立内网位置"
                + ("和持久数据目录。" if engine else "，不开放公网端口。"))


def _paths(db, step):
    base = db.path / "store"
    return base / step["_digest"], base / step["deployment"]


def _file(path, body):
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as fp:
            fp.write(body.encode())
    except FileExistsError:
        require(path.is_file() and path.resolve() == path and path.stat().st_size, "store_image_conflict")


def prepare(db, actor, environment, step):
    """No registry or Docker operations while the journal writer lock is held."""
    info = step["_image"]
    _check(db, db.site(), actor, environment, step, info)
    if info["fetch"]:
        runtime.docker("pull", info["fetch"], timeout=300)
    require(runtime.image_id(info["pin"]) == info["pin"], "image_changed")
    network = info["network"]
    owner = digest([str(db.site_id), step["deployment"]])
    if not runtime.docker("network", "ls", "--filter", "name=^" + network + "$", "--format", "{{.Name}}"):
        runtime.docker("network", "create", "--internal", "--label", "loom.store=" + owner, network)
    actual = runtime.docker("network", "inspect", "--format",
                            '{{.Internal}} {{.Driver}} {{index .Labels "loom.store"}}', network)
    require(actual == "true bridge " + owner, "store_image_conflict")
    root, local = _paths(db, step)
    require(root.resolve() == root and local.resolve() == local, "invalid_data_path")
    (root / "deploy").mkdir(parents=True, exist_ok=True)
    _file(root / "deploy/deployment.yaml", info["body"])
    if info["engine"]:
        local.mkdir(mode=0o700, exist_ok=True)
        require(os.name == "nt" or not local.stat().st_mode & 0o077, "invalid_data_path")
        (local / "data").mkdir(exist_ok=True)
        prefix = "requirepass " if info["engine"] == "redis" else ""
        _file(local / "auth", prefix + secrets.token_hex(32) + "\n")
        # The official Redis entrypoint drops root before opening redis.conf.
        # Only the mounted file is readable inside the container. Host access
        # is gated by the private parent directory above.
        if prefix:
            (local / "auth").chmod(0o444)


def materialize(site, placements):
    for p in placements.values():
        require(site.setdefault("pins", {}).setdefault(p["pin_key"], p["pin"]) == p["pin"], "image_changed")
        require(site["sources"].setdefault(p["source"], p["record"]) == p["record"], "source_binding_conflict")
        env = site["environments"][p["environment"]]
        require(env.setdefault("slots", {}).setdefault(p["name"], p["slot"]) == p["slot"], "store_image_conflict")


def enroll(db, actor, environment, step):
    site = db.site()
    info = step["_image"]
    grant = _check(db, site, actor, environment, step, info)
    require(not db.pending(), "busy")
    root, local = _paths(db, step)
    require(snapshot(root) == step["_digest"], "source_changed")
    app, src, revision = step["application"], step["source"], step["revision"]
    version = dict(path=str(root), digest=step["_digest"],
                   origin=dict(kind="image", label=info["image"], verified=True, sha256=info["pin"][7:]))
    record = dict(project=app, current=revision, revisions={revision: version},
                  store_key=info["key"], store_image=info["image"])
    slot = dict(project=app, source=src)
    conf = dict(provider="docker", network=info["network"])
    if engine := info["engine"]:
        record["official"] = engine
        conf.update(secret_file=str(local/"auth"))
        slot.update(units={engine: conf}, data_service=engine, capabilities=[engine], data=dict(db=str(local/"data")))
    else:
        conf.update(members=[dict(name="primary")], internal=True, restricted=True, wait=30,
                    container_port=loads(info["body"])["endpoints"]["main"]["port"])
        slot.update(units=dict(server=conf), max_replicas=1)
    row = dict(environment=environment, name=step["slot"], source=src, slot=slot,
               pin_key=info["pin_key"], pin=info["pin"], record=record)
    db.put("store_placement", step["deployment"], row)
    materialize(site, {step["deployment"]: row})
    choices = [item for item, action, _, _ in Catalog(db, site, grant).proposals(
        dict(intent="launch", application=app, environment=environment))
        if item["name"] == step["slot"] and item["source"] == src and action == "publish"]
    require(len(choices) == 1, "store_slot_required")
    step["_choice"] = choices[0]["ref"]
