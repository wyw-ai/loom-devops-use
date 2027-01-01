"""Explicit, read-only host observation. Never call reconcile (even probe may write).

Check only the registered slot, not caller-supplied paths, commands or host names.
rollback_verified concerns the *current artifact*, not the safety of a rollout.
"""

import re
from pathlib import Path, PurePosixPath

from manager.provenance import unit_digests
from manager.units import slot_for
from providers import local_bundle, local_oic, replicas, runtime
from sdk.contract import Refusal, digest, label, loads, require
from sdk.manifest import read_document, snapshot
from sdk.manifest import sha as file_sha

_ERRORS = (Refusal, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError)
_SHA = re.compile("[a-f0-9]{64}")
_IMAGE = re.compile("sha256:[a-f0-9]{64}")


def _result(state, reason, **facts):
    return {
        "state": state,
        "reason": reason,
        "ready": False,
        "digest": None,
        "rollback_verified": False,
        **facts,
    }


def _receipt(conf, bundle):
    """The ownership receipt belongs to the exact binding, not just the app name."""
    local = conf["local"]
    key = digest([local["config"], local["host"], local["channel"], conf["package"]])
    base = Path(local.get("state_dir", Path(local["config"]).parent / ".loom-devops-oic"))
    path = base / (key + ".json")
    require(path.resolve() == path and not path.is_symlink(), "invalid_path")
    try:
        record = loads(path.read_bytes())
    except FileNotFoundError:
        return None
    identity = [local.get("user"), conf["instance"]]
    if bundle:
        identity.extend([conf["service"], sorted(conf["bundle_packages"]), conf.get("inputs", {})])
    else:
        identity.append(conf.get("config", {}))
    require(record["binding"] == digest(identity), "unexpected_instance")
    require(not record.get("pending_rollout"), "pending_rollout")
    return record


def _local_app(conf, package, expected, count):
    bundle = package.startswith("bundle:")
    (local_bundle if bundle else local_oic).validate(conf, package, expected)
    local = conf["local"]
    local_oic._check_status(local_oic._cli(local, "status"), local)
    view = local_oic._cli(local, "inspect", package)
    if view is None:
        return _result("absent", "not_installed")
    sha = view["sha256"]
    require(_SHA.fullmatch(sha), "invalid_package")
    if not view["instances"]:
        return _result("absent", "not_installed", package_sha256=sha)
    if len(view["instances"]) != 1:
        return _result("drift", "ambiguous_instance", package_sha256=sha)
    (row,) = view["instances"]
    revision = row["revision"]
    require(_SHA.fullmatch(revision), "invalid_revision")
    facts = {"package_sha256": sha, "revision": revision}
    if row["instance_id"] != conf["instance"] or row["owner"] != "local":
        return _result("drift", "identity_changed", **facts)
    if bundle:
        packages = sorted(conf["bundle_packages"])
        members = view["packages"]
        exports = row.get("exports") or {}
        if (
            view["bundle"] != package.removeprefix("bundle:")
            or view["host"] != local["host"]
            or view["channel"] != local["channel"]
            or sorted(p["name"] for p in members) != packages
            or row["package"] not in packages
            or exports.get("instance_ref") != conf["service"]["name"]
            or sorted(exports.get("actions", [])) != sorted(conf["service"]["actions"])
        ):
            return _result("drift", "identity_changed", **facts)
    else:
        members = [view]
        if view["name"] != package or row["package"] != package or view["references"] != [conf["instance"]]:
            return _result("drift", "identity_changed", **facts)
    ready = (
        row["ready"] is True
        and row["registered"] is True
        and row.get("autostart") is True
        and (not bundle or row["published"] is True)
        and row.get("replicas", 1) == row.get("ready_replicas", 1) == count
    )
    facts["ready"] = ready
    record = _receipt(conf, bundle)
    if record is None:
        # Some legacy slots have an operator-pinned installation approval but
        # no receipt yet. Never fall back to it if a receipt exists but changed.
        approval = conf.get("adoption")
        if not approval:
            return _result("unknown", "missing_receipt", **facts)
        baseline = expected if bundle else local_oic._installed_version(conf, package, view["source"])
        record = {
            "revision": approval["revision"],
            "packages": [{"digest": baseline, "sha256": approval["sha256"]}],
        }
        facts["ownership"] = "adoption"
    else:
        facts["ownership"] = "receipt"
    # OIC hashes installed bytes differently to the DevOps source snapshot.
    # Only a unique, matching receipt can relate those two digests.
    matches = [
        entry["digest"]
        for entry in record["packages"]
        if entry["sha256"] == sha
        and entry["digest"] in conf["releases"]
        and all(
            p["source"] == str(Path(conf["releases"][entry["digest"]]))
            and p["sha256"] == sha
            and not p.get("registry")
            for p in members
        )
    ]
    if len(matches) != 1 or not _SHA.fullmatch(matches[0]):
        return _result("drift", "package_changed", **facts)
    facts["digest"] = matches[0]
    if matches[0] != expected:
        return _result("drift", "package_changed", **facts)
    if record["revision"] != revision:
        return _result("drift", "revision_changed", **facts)
    source = Path(conf["releases"][expected])
    if source.resolve() != source or not source.is_file() or snapshot(source.parent) != expected:
        return _result("drift", "source_changed", **facts)
    # validate only parses an app manifest. A bundle cannot be proven reinstallable
    # by invoking an upgrade preview, which would create a plan on the device.
    if not bundle:
        try:
            proof = local_oic._cli(local, "validate", str(source))
            facts["rollback_verified"] = ready and proof["valid"] is True and proof["app"] == package
        except _ERRORS:
            pass
    if not ready:
        return _result("drift", "not_ready", **facts)
    return _result("match", "verified" if facts.get("rollback_verified") else "rollback_unverified", **facts)


def _containers(project, service):
    """Select only this service. Exclude environment, command and probe logs."""
    keys = ("com.docker.compose.project", "com.docker.compose.service")
    ids = runtime.docker(
        "ps",
        "--all",
        "--no-trunc",
        "--quiet",
        "--filter",
        f"label={keys[0]}={label(project)}",
        "--filter",
        f"label={keys[1]}={label(service)}",
        timeout=8,
    ).splitlines()
    if len(ids) != 1:
        return None if not ids else {"ambiguous": True}
    require(_SHA.fullmatch(ids[0]), "invalid_container")
    fields = {
        "id": ".Id",
        "name": ".Name",
        "image": ".Image",
        "running": ".State.Running",
        "mode": ".HostConfig.NetworkMode",
        "networks": ".NetworkSettings.Networks",
        "mounts": ".Mounts",
        "ports": ".HostConfig.PortBindings",
        "project": f'index .Config.Labels "{keys[0]}"',
        "service": f'index .Config.Labels "{keys[1]}"',
        "hash": 'index .Config.Labels "com.docker.compose.config-hash"',
    }
    fmt = "[" + ",".join("{{json (" + field + ")}}" for field in fields.values())
    fmt += ',{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}}]'
    data = loads(runtime.docker("inspect", "--type", "container", "--format", fmt, ids[0], timeout=8))
    row = dict(zip([*fields, "health"], data, strict=True))
    require(
        row["id"] == ids[0]
        and _IMAGE.fullmatch(row["image"])
        and row["project"] == project
        and row["service"] == service,
        "inventory_changed",
    )
    return row


def _resource(doc, project, kind, name):
    cfg = (doc.get(kind) or {}).get(name) or {}
    return cfg.get("name") or (name if cfg.get("external") else project + "_" + name)


def _mounts(doc, project, spec):
    mounts = {}
    for entry in spec.get("volumes", []):
        if isinstance(entry, str):
            parts = entry.split(":")
            require(len(parts) in (2, 3), "invalid_mount")
            source, target = parts[:2]
            read_only = len(parts) == 3 and "ro" in parts[2].split(",")
            kind = "bind" if source.startswith("/") else "volume"
        else:
            source, target = entry["source"], entry["target"]
            kind, read_only = entry["type"], entry.get("read_only", False)
        require(target not in mounts and kind in ("bind", "volume"), "invalid_mount")
        if kind == "volume":
            source = _resource(doc, project, "volumes", source)
        mounts[target] = (kind, source, not read_only)
    return mounts


def _network(doc, project, spec, row, peers):
    mode = spec.get("network_mode")
    if mode:
        if mode.startswith("service:"):
            peer = peers.get(mode[8:]) or {}
            require(peer.get("id"), "unknown_network_owner")
            mode = "container:" + peer["id"]
        return row["mode"] == mode
    expected = {_resource(doc, project, "networks", name) for name in spec.get("networks") or ["default"]}
    return row["mode"] in expected and set(row["networks"]) == expected


def _available(image):
    try:
        return runtime.image_id(image) == image
    except _ERRORS:
        return False


def _bound_file(value, mounts):
    """Hash only an executor-visible host file exposed by a read-only bind."""
    require(isinstance(value, str) and value, "invalid_path")
    path = Path(value)
    require(path.is_absolute() and ".." not in path.parts, "invalid_path")
    visible = False
    for dest, mount in mounts.items():
        if mount["Type"] != "bind":
            continue
        root = Path(mount["Source"])
        if not path.is_relative_to(root):
            continue
        require(mount["RW"] is False, "invalid_mount")
        target = PurePosixPath(dest).joinpath(*path.relative_to(root).parts)
        # A nested volume can hide the file from the running application.
        if not any(other != dest and target.is_relative_to(other) and PurePosixPath(other).is_relative_to(dest)
                   for other in mounts):
            visible = True
    require(visible, "invalid_mount")
    require(path.resolve(strict=True) == path and path.is_file() and not path.is_symlink(), "invalid_path")
    before = path.stat()
    value = file_sha(path)
    after = path.stat()
    require(path.resolve(strict=True) == path and before.st_dev == after.st_dev
            and before.st_ino == after.st_ino and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns,
            "source_changed")
    return value


def _container_evidence(row, peer, source_files, details=None):
    """Bind the same instance, files and attachments for observation and promotion."""
    paths = [] if source_files is None else source_files
    require(isinstance(paths, list) and len(set(paths)) == len(paths), "invalid_path")
    mounts = {m["Destination"]: m for m in row["mounts"]}
    require(len(mounts) == len(row["mounts"]), "invalid_mount")
    files = [_bound_file(path, mounts) for path in paths]
    networks = {name: [net.get("NetworkID"), sorted(net.get("Aliases") or [])]
                for name, net in (row["networks"] or {}).items()}
    identity = digest([row["project"], row["service"], row["id"], row["name"], row["hash"], row["image"],
                       row["ports"], row["mode"], networks, mounts, peer, paths, files])
    if details is not None:
        # Only the explicit host CLI receives this review summary, never the API or journal.
        details.update(id=row["id"], config_hash=row["hash"], networks=sorted(networks),
                       ports=sorted((row["ports"] or {}).keys()), mounts=sorted(mounts), peer=peer)
    # The name alone can be re-used by a different container. Keep only the private proof.
    container = dict(target=digest(row["name"].removeprefix("/")), instance=digest(row["id"]))
    return dict(identity=identity, files=files, container=container)


def capture_container(project, service, *, peer=None, source_files=None, local=None, details=None):
    """Observe an existing Compose service. Its identity alone cannot authorize a rebuild."""
    try:
        row = _containers(label(project), label(service))
        require(row is not None, "not_installed")
        require(not row.get("ambiguous"), "ambiguous_instance")
        require(row["running"] is True, "health_failed")
        require(_SHA.fullmatch(row["hash"] or ""), "configuration_unverified")
        require(_available(row["image"]), "image_unavailable")
        mode = row["mode"]
        if peer is not None:
            require(label(peer) != service, "unknown_network_owner")
            owner = _containers(project, peer)
            require(owner and owner.get("running") is True and owner["id"] != row["id"]
                    and mode == "container:" + owner["id"], "network_changed")
        else:
            require(mode and not mode.startswith("container:"), "network_changed")
        if row["health"] is None:
            require(isinstance(local, dict), "health_unverified")
            local_oic._check_status(local_oic._cli(local, "status"), local)
        else:
            require(row["health"] == "healthy", "health_failed")
        return _result("match", "verified", ready=True, digest=row["image"],
                       **_container_evidence(row, peer, source_files, details))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        raise Refusal("provider_unavailable") from None


def _observed_container(name, observation, expected):
    current = capture_container(observation["project"], name, peer=observation.get("peer"),
                                source_files=observation.get("source_files"), local=observation.get("local"))
    if current["digest"] != expected:
        return _result("drift", "image_changed", digest=current["digest"])
    if current["files"] != observation["files"]:
        return _result("drift", "source_changed", digest=current["digest"])
    if current["identity"] != observation["identity"]:
        return _result("drift", "identity_changed", digest=current["digest"])
    return current


def _config_hashes(root, doc, roll):
    """Use the local Compose implementation for its own service hashes.

    Never resolve includes, additional files or build inputs during an audit.
    A version without config --hash cannot prove an exact baseline.
    """
    if set(doc) - {"name", "version", "services", "networks", "volumes"}:
        return {}
    external = {"extends", "env_file", "label_file", "build", "provider", "develop", "configs", "secrets"}
    if any(external.intersection(service) for service in doc["services"].values()):
        return {}
    try:
        rows = runtime.command([*runtime.composition(root, roll), "config", "--hash=*"], timeout=8)
        return {
            name: value for name, value in (line.split() for line in rows.splitlines()) if _SHA.fullmatch(value)
        }
    except _ERRORS:
        return {}


def _service(doc, project, step, rows, expected, hashes):
    name = step["service"]
    row = rows[name]
    if row is None:
        return _result("absent", "not_installed")
    if row.get("ambiguous"):
        return _result("drift", "ambiguous_instance")
    # Fingerprint scope and physical identity without returning host details.
    mounts = {
        m["Destination"]: (m["Type"], m.get("Name") if m["Type"] == "volume" else m["Source"], m["RW"])
        for m in row["mounts"]
    }
    facts = {
        "digest": row["image"],
        "ready": row["running"] is True and row["health"] == "healthy",
        "identity": digest(
            [row["id"], row["hash"], row["ports"], mounts, row["mode"], sorted(row["networks"] or {})]
        ),
    }
    if row["image"] != expected:
        return _result("drift", "image_changed", **facts)
    if doc is None:
        return _result("unknown", "source_changed", **facts)
    spec = doc["services"][name]
    if spec["image"] != expected or ("container_name" in spec and row["name"] != "/" + spec["container_name"]):
        return _result("drift", "identity_changed", **facts)
    if not _network(doc, project, spec, row, rows):
        return _result("drift", "network_changed", **facts)
    if len(mounts) != len(row["mounts"]) or _mounts(doc, project, spec) != mounts:
        return _result("drift", "mounts_changed", **facts)
    if not hashes.get(name) or not row["hash"]:
        return _result("unknown", "configuration_unverified", **facts)
    if row["hash"] != hashes[name]:
        return _result("drift", "configuration_changed", **facts)
    if row["running"] is True and row["health"] is None:
        runtime.probe(step["url"], wait=0)
        facts["ready"] = True
    if not facts["ready"]:
        return _result("drift", "not_ready", **facts)
    facts["rollback_verified"] = _available(expected)
    return _result("match", "verified" if facts["rollback_verified"] else "rollback_unverified", **facts)


def _replicas(site, dep, doc, name, conf, expected):
    slots = replicas._slots(site, dep, name, conf, runtime._shape(doc, name))
    rows = []
    for slot in slots:
        row = replicas._owned(slot)
        if not slot["active"]:
            if row and row["State"]["Running"]:
                return _result("drift", "topology_changed")
            continue
        if not row:
            return _result("absent", "not_installed")
        if row["Image"] != expected:
            return _result("drift", "image_changed", digest=row["Image"])
        if not row["State"]["Running"]:
            return _result("drift", "not_ready", digest=expected)
        replicas._check(dict(slot, wait=0), expected, row["Id"])
        rows.append(row["Id"])
    available = _available(expected)
    return _result(
        "match",
        "verified" if available else "rollback_unverified",
        digest=expected,
        ready=True,
        identity=digest(rows),
        rollback_verified=available,
    )


def _private_docker(dep, name, conf, expected):
    from providers import state_mounts
    cname = runtime.docker_name(dep["deployment"], name)
    row = runtime.current(cname)
    if not row:
        return _result("absent", "not_installed")
    if row["Image"] != expected:
        return _result("drift", "image_changed", digest=row["Image"])
    runtime.private_ready(conf, cname, row, 0)
    entries = state_mounts.layout(dep, name, conf, {})
    if entries:
        state_mounts.verify(entries, row, {})
    available = _available(expected)
    return _result("match", "verified" if available else "rollback_unverified",
                   digest=expected, ready=True, identity=digest([row["Id"]]),
                   rollback_verified=available)


def observe(site, deployment, release):
    """Take one observation; errors never carry host messages into public results."""
    spec = release.get("spec") or {}
    names = spec.get("sequence") or []
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return {"units": {}}
    try:
        slot = slot_for(site, deployment)
        pins = unit_digests(release)
        require(
            release["project"] == deployment["project"]
            and len(set(names)) == len(names)
            and set(names) == pins.keys(),
            "topology_changed",
        )
        if "compose" in spec:
            roll = spec["compose"]
            project = roll["project"]
            require(
                slot["compose"] == project
                and slot["services"] == names
                and [s["service"] for s in roll["steps"]] == names,
                "topology_changed",
            )
            hashes = {}
            try:
                root = runtime.root_for(site, release)
                require(file_sha(root / "compose.yaml") == roll["compose_sha256"], "source_changed")
                doc = read_document(root / "compose.yaml")
                hashes = _config_hashes(root, doc, roll)
            except _ERRORS:
                doc = None
            rows = {}
            for name in names:
                try:
                    rows[name] = _containers(project, name)
                except _ERRORS:
                    # Missing entry means unreadable; a successful empty query is None.
                    continue
        else:
            doc = spec["document"]
            require(set(names) == doc["units"].keys(), "topology_changed")
    except _ERRORS as exc:
        reason = (
            "topology_changed" if getattr(exc, "code", None) == "topology_changed" else "provider_unavailable"
        )
        return {"units": {name: _result("unknown", reason) for name in names}}
    result = {}
    for index, name in enumerate(names):
        try:
            if "compose" in spec:
                result[name] = _service(doc, project, roll["steps"][index], rows, pins[name], hashes)
                continue
            unit = doc["units"][name]
            conf = slot["units"][name]
            require(unit["provider"] == conf["provider"], "topology_changed")
            if unit["provider"] == "oic" and conf.get("local"):
                package = doc["artifacts"][unit["artifact"]]["package"]
                result[name] = _local_app(conf, package, pins[name], deployment.get("replicas", 1))
            elif unit["provider"] == "docker" and "managed_compose" in conf:
                from providers import managed_compose
                require(set(conf) == {"provider", "managed_compose"} and names == [name]
                        and deployment.get("replicas", 1) == 1, "topology_changed")
                result[name] = managed_compose.observe(conf["managed_compose"], name, pins[name])
            elif unit["provider"] == "docker" and "observation" in conf:
                require("members" not in conf and deployment.get("replicas", 1) == 1, "topology_changed")
                result[name] = _observed_container(name, conf["observation"], pins[name])
            elif unit["provider"] == "docker" and "members" in conf:
                result[name] = _replicas(site, deployment, doc, name, conf, pins[name])
            elif unit["provider"] == "docker" and conf.get("healthcheck") == "docker":
                result[name] = _private_docker(deployment, name, conf, pins[name])
            else:
                result[name] = _result("unknown", "unsupported_provider")
        except _ERRORS as exc:
            code = getattr(exc, "code", None)
            if code == "not_installed":
                result[name] = _result("absent", "not_installed")
                continue
            reason = {
                "replica_mount_changed": "mounts_changed",
                "state_mount_changed": "mounts_changed",
                "replica_slot_changed": "network_changed",
                "unexpected_instance": "identity_changed",
                "unexpected_package": "package_changed",
                "foreign_container": "identity_changed",
                "topology_changed": "topology_changed",
                "health_failed": "not_ready",
                "network_changed": "network_changed",
                "ambiguous_instance": "ambiguous_instance",
                "invalid_mount": "mounts_changed",
            }.get(code)
            result[name] = _result("drift", reason) if reason else _result("unknown", "provider_unavailable")
    return {"units": result}
