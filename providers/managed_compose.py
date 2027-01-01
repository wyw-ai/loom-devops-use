"""Executor-only lifecycle for a reviewed, single-instance Compose service.

Keep the operator's Compose project in place. Only an image override and the
ownership receipt live under the site's private, deployment-specific directory.
"""

import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from providers import live_inventory as inv, runtime as rt
from sdk.contract import Refusal, compact, digest, label, loads, new, require
from sdk.manifest import sha


def validate(conf, service):
    """Manager-side validation. Host files and Docker are executor-only."""
    require(conf["service"] == label(service) and label(conf["project"])
            and type(conf["wait"]) is int and 0 < conf["wait"] <= 300
            and conf["files"] and len(conf["files"]) == len(set(conf["files"]))
            and set(conf["files"] + conf["env_files"]) == set(conf["sha256"])
            and inv._IMAGE.fullmatch(conf["baseline"]["image"])
            and all(inv._SHA.fullmatch(v) for v in (
                conf["shape"], conf["baseline"]["hash"], conf["baseline"]["instance"],
                *conf["sha256"].values(), *conf["source_sha256"])), "invalid_compose_recipe")
    for name in [conf["state_dir"], conf["directory"], *conf["sha256"], *conf["source_files"]]:
        path = Path(name)
        require(path.is_absolute() and ".." not in path.parts and "," not in name, "invalid_path")
    if conf.get("url") is not None:
        url = urlsplit(conf["url"])
        require(url.scheme == "http" and url.hostname in ("127.0.0.1", "::1") and url.port
                and not url.username and not url.password, "invalid_probe")


def _row(project, service):
    row = inv._containers(project, service)
    require(row is not None, "not_installed")
    require(not row.get("ambiguous"), "ambiguous_instance")
    return row


def _origin(row):
    # Read only the three required labels. Never retain environment values.
    fmt = "[" + ",".join('{{json (index .Config.Labels "com.docker.compose.project.' + key + '")}}'
                         for key in ("working_dir", "config_files", "environment_file")) + "]"
    directory, files, env = loads(rt.docker("inspect", "--type", "container", "--format", fmt,
                                            row["id"], timeout=8))
    require(directory and files and Path(directory).is_absolute(), "configuration_unverified")
    default = Path(directory) / ".env"
    env_files = env.split(",") if env else ([str(default)] if default.is_file() else [])
    if env_files == [os.devnull]:
        env_files = []
    return dict(directory=directory, files=files.split(","), env_files=env_files)


def _inputs(conf):
    root = Path(conf["directory"])
    require(root.is_absolute() and root.resolve() == root and root.is_dir(), "invalid_path")
    hashes = {}
    for value in conf["files"] + conf["env_files"]:
        path = Path(value)
        require(path.is_absolute() and path.resolve() == path and path.is_file(), "source_changed")
        hashes[value] = sha(path)
    return hashes


def _shape(row):
    # IDs change on recreation. Port bindings, mount sources and networks may not.
    mounts = {m["Destination"]: m for m in row["mounts"]}
    return digest([row["name"], row["mode"], sorted(row["networks"] or {}), row["ports"], mounts])


def _override(conf, image, *, create=False):
    require(inv._IMAGE.fullmatch(image), "bad_image")
    path = Path(conf["state_dir"]) / (image[7:] + ".json")
    content = compact({"services": {conf["service"]: {"image": image}}}).encode()
    if create and not path.exists():
        _write(path, content)
    require(path.resolve() == path and path.is_file() and path.read_bytes() == content, "source_changed")
    return str(path)


def _args(conf, override=None):
    args = [*rt.compose_argv(), "--project-directory", conf["directory"], "-p", conf["project"]]
    for path in conf["env_files"] or [os.devnull]:
        args.extend(["--env-file", path])
    for path in conf["files"]:
        args.extend(["-f", path])
    if override:
        args.extend(["-f", override])
    return args


def _hash(args, service):
    fields = rt.command([*args, "config", "--hash", service], timeout=15).split()
    require(len(fields) == 2 and fields[0] == service and inv._SHA.fullmatch(fields[1]),
            "configuration_unverified")
    return fields[1]


def _recipe(conf):
    require(_inputs(conf) == conf["sha256"], "source_changed")
    args = _args(conf)
    name = conf["service"]
    require(_hash(args, name) == conf["baseline"]["hash"], "configuration_changed")
    # Compose excludes replicas and dependencies from its service hash. Do
    # not recreate a namespace owner or let 'up' create extra instances. A
    # companion joined with "service:<name>" keeps its binding to the replaced
    # instance after 'up --no-deps', for every shared namespace, not only the
    # network one.
    services = loads(rt.command([*args, "config", "--format", "json"], timeout=15))["services"]
    spec = services[name]
    require(spec.get("scale", 1) == 1 and spec.get("deploy", {}).get("replicas", 1) == 1
            and not any(s.get(field) == "service:" + name for s in services.values()
                        for field in ("network_mode", "pid", "ipc", "uts")),
            "topology_changed")


def _healthy(conf, row):
    require(row["running"] and row["health"] in (None, "healthy"), "health_failed")
    if conf.get("url"):
        rt.probe(conf["url"], conf["wait"])
    else:
        require(row["health"] == "healthy", "health_unverified")


def capture(observation, service, image, *, state_dir, url=None, wait=90):
    """Read-only, repeatable promotion proof bound to the actual observed instance."""
    require(not observation.get("peer"), "unknown_network_owner")
    project = label(observation["project"])
    row = _row(project, label(service))
    require(row["image"] == image and rt.image_id(image) == image, "image_changed")
    require(row["mode"] and not row["mode"].startswith("container:"), "network_changed")
    paths = observation.get("source_files", [])
    proof = inv._container_evidence(row, None, paths)
    require(proof["identity"] == observation["identity"] and proof["files"] == observation["files"],
            "identity_changed")
    base = dict(instance=proof["container"]["instance"], image=image, hash=row["hash"],
                identity=proof["identity"])
    conf = dict(project=project, service=service, state_dir=str(state_dir), baseline=base,
                source_files=paths, source_sha256=proof["files"], shape=_shape(row),
                url=url, wait=wait, **_origin(row))
    conf["sha256"] = _inputs(conf)
    validate(conf, service)
    _recipe(conf)
    _healthy(conf, row)
    require(_inputs(conf) == conf["sha256"], "source_changed")
    _check(conf, _row(project, service), base)
    return conf


def _write(path, data):
    require(path.resolve() == path, "invalid_path")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(new("writing"))
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _save(conf, current, pending=None):
    receipt = dict(owner=digest(conf), current=current, pending=pending)
    _write(Path(conf["state_dir"]) / "receipt.json", compact(receipt).encode())


def _check(conf, row, approved, *, failed_target=False):
    require(row["image"] == approved["image"], "image_changed")
    require(row["hash"] == approved["hash"], "configuration_changed")
    if "instance" in approved:
        require(digest(row["id"]) == approved["instance"], "identity_changed")
    origin = _origin(row)
    files = conf["files"]
    if approved.get("override"):
        override = _override(conf, approved["image"])
        files = [*files, override]
        require(_hash(_args(conf, override), conf["service"]) == row["hash"], "configuration_changed")
    require(origin["directory"] == conf["directory"] and origin["files"] == files
            and origin["env_files"] == conf["env_files"], "configuration_changed")
    if failed_target:
        # A replacement can fail before Docker attaches its networks, or
        # introduce a volume from its own image. Only undo the exact failed
        # service with the recorded image, override and Compose fingerprint.
        return None
    require(_shape(row) == conf["shape"], "identity_changed")
    proof = inv._container_evidence(row, None, conf["source_files"])
    require(proof["files"] == conf["source_sha256"], "source_changed")
    if row["running"] and "identity" in approved:
        require(proof["identity"] == approved["identity"], "identity_changed")
    return proof


def _live(conf, service, *, recovery=None):
    validate(conf, service)
    _recipe(conf)
    path = Path(conf["state_dir"]) / "receipt.json"
    require(path.resolve() == path, "invalid_path")
    current, pending = conf["baseline"], None
    if path.exists():
        receipt = loads(path.read_bytes())
        require(receipt["owner"] == digest(conf), "identity_changed")
        current, pending = receipt["current"], receipt["pending"]
    if pending:
        # Only the same journaled operation may undo an interrupted or unhealthy
        # switch. A health check must never enroll a replacement by observation.
        require((pending["operation"], pending["restore"]) == recovery, "pending_rollout")
    row = inv._containers(conf["project"], service)
    if not row and pending:
        return None, current, None
    require(row, "not_installed")
    require(not row.get("ambiguous"), "ambiguous_instance")
    replacement = bool(pending and digest(row["id"]) != current["instance"])
    if replacement:
        current = pending["target"]
    failed = bool(pending and pending["restore"] != current["image"])
    proof = _check(conf, row, current, failed_target=failed)
    if proof and row["running"]:
        current = dict(current, identity=proof["identity"])
    return row, dict(current, instance=digest(row["id"])), proof


def observe(conf, service, expected):
    """Return only redacted facts, with no filesystem writes or lifecycle calls."""
    try:
        row, _, proof = _live(conf, service)
        require(row["image"] == expected, "image_changed")
        _healthy(conf, row)
        available = inv._available(expected)
        return inv._result("match", "verified" if available else "rollback_unverified",
                           ready=True, digest=expected, rollback_verified=available, **proof)
    except Refusal as exc:
        if exc.code in ("image_changed", "identity_changed", "configuration_changed", "source_changed"):
            return inv._result("drift", exc.code)
        raise


def action(conf, service, image, intent, key):
    require(intent in ("apply", "probe", "restart", "start", "stop", "undeploy"), "invalid_action")
    require(inv._IMAGE.fullmatch(image), "bad_image")
    operation, _, suffix = key.partition(":")
    recovery = (operation, image) if intent == "apply" and suffix == "recovery:" + service else None
    row, current, _ = _live(conf, service, recovery=recovery)
    require(rt.image_id(image) == image, "image_changed")
    if intent != "apply":
        require(current["image"] == image, "image_changed")
        if intent in ("stop", "undeploy"):
            if row["running"]:
                rt.docker("stop", row["id"])
            if intent == "undeploy":
                rt.docker("rm", row["id"])
            return
        if intent == "restart" or intent == "start" and not row["running"]:
            # Target the exact verified instance. No Compose dependencies restart.
            rt.docker(intent, row["id"])
            end = time.monotonic() + conf["wait"]
            row = _row(conf["project"], service)
            while row["health"] == "starting" and time.monotonic() < end:
                time.sleep(.5)
                row = _row(conf["project"], service)
            _check(conf, row, current)
        _healthy(conf, row)
        return
    if row and row["image"] == image and row["running"]:
        _healthy(conf, row)
        if recovery:
            _save(conf, current)
        return
    if not recovery:
        require(rt.image_id(current["image"]) == current["image"], "rollback_unverified")
    override = _override(conf, image, create=True)
    args = _args(conf, override)
    target = dict(image=image, hash=_hash(args, service), override=True)
    require(_inputs(conf) == conf["sha256"], "source_changed")
    require(inv._containers(conf["project"], service) == row, "live_state_changed")
    pending = dict(operation=operation, target=target, restore=image if recovery else current["image"])
    _save(conf, current, pending)
    failure = None
    try:
        rt.command([*args, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "--wait",
                    "--wait-timeout", str(conf["wait"]), service], timeout=conf["wait"] + 30)
    except Refusal as exc:
        if exc.code == "outcome_unknown":
            raise
        failure = exc
    # Compose can return nonzero after creating the replacement. Pin its ID
    # before handing control back to the executor's recovery job.
    row = inv._containers(conf["project"], service)
    if row and not row.get("ambiguous") and digest(row["id"]) != current["instance"]:
        target["instance"] = digest(row["id"])
        _save(conf, current, pending)
    if failure:
        raise failure
    require(row and not row.get("ambiguous"), "identity_changed")
    proof = _check(conf, row, target)
    _healthy(conf, row)
    _save(conf, dict(target, instance=digest(row["id"]), identity=proof["identity"]))
