"""Site side adapters. Manifests name capabilities, never host paths or commands."""

import os
import re
import shlex
import shutil
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from providers import oic
from sdk.contract import Refusal, compact, digest, label, loads, require
from sdk.manifest import inside, manifest, sha, snapshot, validate_endpoints


def command(argv, timeout=120, stdin=None):
    try:
        result = subprocess.run(
            argv,
            input=stdin,
            env={k: v for k, v in os.environ.items() if k.upper() not in (
                "LOOM_DEVOPS_DATABASE_URL", "LOOM_DEVOPS_LOCAL_CONSOLE", "LOOM_DEVOPS_LOCAL_AGENT",
                "LOOM_SEED_PG_ADMIN_URL", "LOOM_REDIS_URL", "DEEPSEEK_API_KEY", "LOOM_LOGIN_JSON")},
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            text=True,
            encoding="utf8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        raise Refusal("outcome_unknown") from None
    except OSError:
        raise Refusal("provider_offline") from None
    require(result.returncode == 0, "provider_failed", exit_code=result.returncode)
    return result.stdout.strip()


def docker(*args, timeout=120):
    return command(["docker", *args], timeout)


def compose_argv():
    try:
        command(["docker", "compose", "version"], timeout=5)
    except Refusal:
        return ["docker-compose"]
    return ["docker", "compose"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def probe(url, wait=12, *, tls=None):
    parts = urlsplit(url)
    require(
        parts.scheme == ("https" if tls is not None else "http")
        and parts.hostname in ("127.0.0.1", "::1")
        and parts.port
        and not parts.username
        and not parts.password,
        "invalid_probe",
    )
    end = time.monotonic() + min(120, wait)
    handlers = [urllib.request.ProxyHandler({}), NoRedirect]
    if tls is not None:
        require(tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED, "invalid_probe_ca")
        handlers.append(urllib.request.HTTPSHandler(context=tls))
    opener = urllib.request.build_opener(*handlers)
    while True:
        try:
            with opener.open(url, timeout=1) as res:
                if 200 <= res.status < 300:
                    return
        except urllib.error.HTTPError as error:
            error.close()
        except OSError:
            pass
        if time.monotonic() >= end:
            raise Refusal("health_failed")
        time.sleep(0.25)


def resolve(site, project, revision):
    source = site["sources"].get(project["source"])
    require(source and source["project"] == project["project"], "unknown_source")
    require(revision not in source.get("retired", []), "offline_restore_required")
    ref = source["revisions"].get(revision)
    require(ref, "unknown_revision")
    try:
        root = Path(ref["path"]).resolve(strict=True)
    except OSError:
        raise Refusal("offline_restore_required") from None
    fingerprint = snapshot(root)
    require(fingerprint == ref["digest"], "source_changed")
    if source.get("format") == "compose":
        roll = loads(inside(root, "rollout.json").read_text(encoding="utf8"))
        require(
            sha(inside(root, "compose.yaml")) == roll["compose_sha256"],
            "compose_changed",
        )
        label(roll["project"])
        seq = [label(step["service"]) for step in roll["steps"]]
        require(seq and len(seq) == len(set(seq)), "bad_rollout")
        for step in roll["steps"]:
            require(
                step.get("url") and re.fullmatch("sha256:[0-9a-f]{64}", step["image"]),
                "unpinned_image",
            )
        spec = dict(
            sequence=seq,
            compose=roll,
            document={
                "maintenance": {"on_failure": "rollback"},
                "endpoints": validate_endpoints(
                    roll.get("endpoints", {}), {label(name): {} for name in seq}
                ),
            },
        )
    else:
        spec = manifest(root, project["manifest"], project["project"],
                        delivery=None if source.get("github") else source.get("delivery"))
    release = dict(
        spec=spec,
        digest=fingerprint,
        revision=revision,
        source=project["source"],
        project=project["project"],
        manifest=project["manifest"],
    )
    from manager.sources import origin
    proof=origin(source,revision,fingerprint)
    if proof:
        release["origin"]=proof
    if source.get("base_image"):
        # A host-approved local base must remain the sole, literal FROM. A
        # mutable checkout may not substitute another image or builder stage.
        items = list(spec["document"]["artifacts"].values())
        require(len(items) == 1 and items[0].get("dockerfile"), "image_changed")
        lines = inside(root, items[0]["dockerfile"]).read_text(encoding="utf-8-sig").splitlines()
        instructions = [s.split() for s in lines if s.strip() and not s.lstrip().startswith("#")]
        require(instructions and instructions[0][0].lower() == "from"
                and instructions[0][1:] == [source["base_image"]["tag"]]
                and not any(s[0].lower() == "from" for s in instructions[1:]), "image_changed")
        release["base_image"] = source["base_image"]
    if source.get("official") in ("registry", "chat") and not source.get("github"):
        release["official"] = source["official"]
    if source.get("official") in ("postgres", "redis") and not source.get("github"):
        release["official"] = source["official"]
        if ref.get("image_ref"):
            require(re.fullmatch(source["official"] + r"@sha256:[a-f0-9]{64}", ref["image_ref"]),
                    "bad_image")
            release["image_ref"] = ref["image_ref"]
    return release


def root_for(site, release):
    source = site["sources"].get(release["source"])
    require(source and source.get("project") == release["project"], "source_denied")
    require(
        release["revision"] not in source.get("retired", []), "offline_restore_required"
    )
    rec = source.get("revisions", {}).get(release["revision"])
    require(rec and rec.get("path"), "offline_restore_required")
    require(rec.get("digest") == release["digest"], "source_changed")
    try:
        root = Path(rec["path"]).resolve(strict=True)
    except OSError:
        raise Refusal("offline_restore_required") from None
    require(snapshot(root) == release["digest"], "source_changed")
    return root


def image_id(image):
    result = docker("image", "inspect", "--format", "{{.Id}}", image)
    require(re.fullmatch("sha256:[0-9a-f]{64}", result), "bad_image")
    return result


def composition(root, roll):
    return [
        *compose_argv(),
        "--env-file",
        os.devnull,
        "--project-name",
        roll["project"],
        "-f",
        str(root / "compose.yaml"),
    ]


def build(site, release):
    root = root_for(site, release)
    spec = release["spec"]
    require(not spec.get("missing"), "deployment_inputs_required", missing=spec.get("missing", []))
    artifacts = {}
    if "compose" in spec:
        roll = spec["compose"]
        inspected = loads(
            command([*composition(root, roll), "config", "--format", "json"])
        )
        for step in roll["steps"]:
            unit = step["service"]
            image = inspected["services"][unit]["image"]
            require(
                image == step["image"] and image_id(image) == image, "image_changed"
            )
            artifacts[unit] = image
    else:
        doc = spec["document"]
        needed = {unit["artifact"] for unit in doc["units"].values()}
        for name in sorted(needed):
            item = doc["artifacts"][name]
            if item["kind"] == "image":
                if item["source"] == "project":
                    base = root if doc["version"] == 2 else inside(root, release["manifest"]).parent
                    path = inside(base, item["build"])
                    flags = ["-f", str(inside(root, item["dockerfile"]))] if "dockerfile" in item else []
                    pinned = release.get("base_image")
                    if pinned:
                        require(image_id(pinned["tag"]) == pinned["image"], "image_changed")
                    tag = "loom-managed:" + digest([release["digest"], release["project"],
                                                    release["manifest"], name, item])[:32]
                    docker(
                        "build",
                        "--network=none",
                        *flags,
                        "--label",
                        "loom.artifact=" + tag,
                        "-t",
                        tag,
                        str(path),
                        timeout=600,
                    )
                    if pinned:
                        require(image_id(pinned["tag"]) == pinned["image"], "image_changed")
                    artifacts[name] = image_id(tag)
                else:
                    key = item["image"] + ":" + item["version"]
                    pin = site.get("pins", {}).get(key)
                    image = release.get("image_ref", key) if item["image"] == release.get("official") else key
                    proof = release.get("origin") or {}
                    if proof.get("kind") == "image" and proof.get("verified"):
                        require(pin == "sha256:" + proof["sha256"], "image_changed")
                        if site["sources"][release["source"]].get("store_image"):
                            # A manifest digest isn't necessarily the config digest.
                            # The store resolved and approved this exact local image ID.
                            image = pin
                    require(pin and image_id(image) == pin, "image_changed")
                    artifacts[name] = pin
            elif item["kind"] == "oiapp" and item.get("source") == "offline":
                require(
                    re.fullmatch("[0-9a-f]{64}", item["version"]),
                    "package_not_approved",
                )
                artifacts[name] = item["version"]
            else:
                # Only trusted site adapters can create native or OIC artefacts.
                desc = site["sources"][release["source"]]
                reply = adapter(
                    desc.get("builder"),
                    "build",
                    dict(
                        revision=release["revision"],
                        artifact=name,
                        source_digest=release["digest"],
                    ),
                )
                require(
                    re.fullmatch("[0-9a-f]{64}", reply.get("digest", "")),
                    "build_unverified",
                )
                artifacts[name] = reply["digest"]
    root_for(site, release)
    return artifacts


def _provider_failure(reply):
    # Expose only actionable, known failures, never a raw adapter message.
    code = reply.get("code") if isinstance(reply, dict) else None
    if isinstance(code, str) and code in {
        "service_not_ready", "service_not_running", "process_exited", "runtime_missing",
        "runtime_download_failed", "runtime_digest_mismatch", "runtime_platform_unavailable",
        "sandbox_unavailable", "sandbox_not_ready", "sandbox_registration_failed",
        "native_build_failed", "allocation_missing", "binding_changed", "changed_source",
        "model_connection_required", "oic_disconnected", "service_configuration_failed",
    }:
        return code
    return "provider_rejected"


def adapter(config, action, payload):
    require(config and config.get("argv"), "provider_not_configured")
    raw = command(
        config["argv"],
        timeout=min(720 if action == "build" else 300, config.get("timeout", 60)),
        stdin=compact(dict(action=action, **payload)),
    )
    try:
        reply = loads(raw)
        require(
            isinstance(reply, dict) and reply.get("ok") is True,
            _provider_failure(reply)
        )
        return reply
    except ValueError:
        raise Refusal("provider_invalid_response") from None


def _shape(doc, name):
    endpoints = [v for v in doc.get("endpoints", {}).values() if v["unit"] == name]
    require(len(endpoints) == 1, "unique_replica_endpoint_required")
    return endpoints[0]


def config_for(env, ref, release):
    # One site slot has exactly one owner. A second deployment cannot claim it.
    slot = env.get("slots", {}).get(ref)
    require(slot and slot["project"] == release["project"], "slot_unavailable")
    if "data_service" in slot:
        from providers import data_service
        data_service.validate(slot, release)
        return slot
    if "local_service" in slot:
        from providers import official_apps
        official_apps.validate(slot, release)
    spec = release["spec"]
    require(not spec.get("missing"), "deployment_inputs_required", missing=spec.get("missing", []))
    if "compose" in spec:
        roll = spec["compose"]
        require(
            slot.get("compose") == roll["project"]
            and slot.get("services") == spec["sequence"],
            "topology_changed",
        )
        return slot
    doc = spec["document"]
    checks = set(
        doc.get("maintenance", {}).get("before_update", [])
        + doc.get("maintenance", {}).get("verify", [])
    )
    for name, unit in doc["units"].items():
        conf = slot.get("units", {}).get(name)
        require(
            conf and conf.get("provider") == unit["provider"],
            "provider_not_configured",
            unit=name,
        )
        checks.update(unit.get("ready", []))
        if "managed_compose" in conf:
            from providers import managed_compose
            require(unit["provider"] == "docker" and set(conf) == {"provider", "managed_compose"}
                    and spec["sequence"] == [name] and list(slot["units"]) == [name]
                    and doc["artifacts"][unit["artifact"]]["kind"] == "image", "topology_changed")
            managed_compose.validate(conf["managed_compose"], name)
        elif unit["provider"] == "docker" and "members" in conf:
            from providers import replicas
            replicas.validate(conf, _shape(doc, name))
        elif unit["provider"] == "docker" and "observation" in conf:
            require(slot.get("adopt_only"), "adoption_blocked")
        elif unit["provider"] == "docker" and conf.get("healthcheck") == "docker":
            _private_docker(conf)
        elif unit["provider"] == "docker":
            require(
                not {"healthcheck", "health_argv", "network", "tmpfs_mib"} & conf.keys()
                and conf.get("url")
                and 0 < int(conf["port"]) <= 65535
                and 0 < int(conf["container_port"]) <= 65535,
                "probe_missing",
            )
        elif unit["provider"] == "oic" and conf.get("local"):
            from providers import local_bundle, local_oic
            item = doc["artifacts"][unit["artifact"]]
            require(item["source"] == "offline", "package_not_approved")
            provider = local_bundle if item["package"].startswith("bundle:") else local_oic
            provider.validate(conf, item["package"], item["version"])
        elif unit["provider"] == "oic" and conf.get("url"):
            item = doc["artifacts"][unit["artifact"]]
            require(item["source"] == "offline", "package_not_approved")
            oic.approved(conf, item["package"], item["version"])
        else:
            require(conf.get("argv"), "provider_not_configured")
    require(checks <= slot.get("checks", {}).keys(), "probe_missing")
    return slot


def docker_name(deployment, unit):
    return "ld-" + digest([deployment, unit])[:26]


def _discard_container(row, stateful):
    """Keep mounts and let the application flush before releasing its exclusive state."""
    if stateful:
        if row["State"]["Running"]:
            docker("stop", "--time", "-1", row["Id"])
        docker("rm", row["Id"])
    else:
        docker("rm", "-f", row["Id"])


def _ephemeral_mounts(conf):
    """Site-approved writable scratch space, always cleared on restart."""
    from providers.state_mounts import _path, _overlap
    if "tmpfs_mib" not in conf:
        return {}
    config = conf["tmpfs_mib"]
    require(type(config) is dict, "invalid_tmpfs")
    targets = [_path(t, target=True) for s in conf.get("state_mounts", {}).values()
               for t in s.get("targets", [s.get("target")])]
    result = {}
    for target, size in config.items():
        path = _path(target, target=True)
        require(type(size) is int and 1 <= size <= 65536, "invalid_tmpfs")
        require(not any(_overlap(path, old) for old in targets), "overlapping_state_targets")
        targets.append(path)
        result[target] = f"size={size}m,mode=1777"
    return result


def _private_docker(conf):
    """Site-only Docker health probe. No published ports or caller command."""
    require(not {"url", "port", "container_port"} & conf.keys(), "invalid_probe")
    network = conf.get("network")
    args = []
    for target, opts in _ephemeral_mounts(conf).items():
        args.extend(["--tmpfs", f"{target}:{opts}"])
    if "network" in conf:
        require(isinstance(network, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", network)
                and network not in ("bridge", "host", "default"), "invalid_replica_network")
        if network == "none":
            require(not any(s.get("kind") == "identity" for s in conf.get("state_mounts", {}).values()),
                    "invalid_state_identity")
        args.extend(["--network", network])
    if "health_argv" in conf:
        argv = conf["health_argv"]
        require(type(argv) is list and 0 < len(argv) <= 64 and all(
            isinstance(a, str) and 0 < len(a) <= 1024 and not re.search(r"[\x00-\x1f]", a)
            for a in argv), "invalid_probe")
        args.extend(["--health-cmd", shlex.join(argv), "--health-interval", "2s",
                     "--health-timeout", "5s", "--health-retries", "5"])
    return args


def _private_network(conf, row=None):
    network = conf.get("network")
    if network and network != "none":
        actual = docker("network", "inspect", "--format", "{{.Internal}} {{.Driver}} {{.Name}}", network)
        require(actual == "true bridge " + network, "invalid_replica_network")
    if row:
        host = row["HostConfig"]
        require((host.get("Tmpfs") or {}) == _ephemeral_mounts(conf), "state_mount_changed")
        require(not host.get("PortBindings") and not host.get("PublishAllPorts")
                and host["NetworkMode"] in ([network] if network else ["default", "bridge"])
                and set(row["NetworkSettings"]["Networks"]) == {network or "bridge"}, "network_changed")


def private_ready(conf, name, row, wait):
    """Keep checking the same instance. A running process alone is never readiness."""
    cid, image = row["Id"], row["Image"]
    deadline = time.monotonic() + min(wait, 120)
    while True:
        require(row and row["Id"] == cid and row["Image"] == image, "unexpected_instance")
        require(row["State"]["Running"], "health_failed")
        if "health_argv" in conf:
            require(row["Config"].get("Healthcheck", {}).get("Test")
                    == ["CMD-SHELL", shlex.join(conf["health_argv"])], "invalid_probe")
        health = row["State"].get("Health", {}).get("Status")
        require(health, "probe_missing")
        if health == "healthy":
            _private_network(conf, row)
            return row
        require(time.monotonic() < deadline, "health_failed")
        time.sleep(.5)
        row = current(name)


def current(name):
    # Do not change a foreign container that happens to have our expected name.
    rows = docker("ps", "-a", "--filter", "name=^/" + name + "$", "--format", "{{.ID}}")
    if not rows:
        return None
    row = loads(docker("inspect", rows))[0]
    require(
        (row["Config"]["Labels"] or {}).get("loom.deployment") == name,
        "foreign_container",
    )
    return row


def probe_only(slot, release):
    """An observation-only native adapter has no lifecycle operations.

    A captured offline binary named by a snapshot placeholder in an adoption
    slot records identity, not a runnable revision. Normal native recipes,
    Compose transfers and OIC installations are unaffected.
    """
    doc = release.get("spec", {}).get("document", {})
    for name, conf in slot.get("units", {}).items():
        if conf.get("provider") != "native":
            continue
        if conf.get("probe_only") is True:
            return True
        unit = doc.get("units", {}).get(name, {})
        artifact = doc.get("artifacts", {}).get(unit.get("artifact"), {})
        if (slot.get("adopt_only") and unit.get("provider") == "native"
                and artifact.get("kind") == "binary" and artifact.get("source") == "offline"
                and artifact.get("version") == "snapshot"):
            return True
    return False


def action(site, slot, dep, release, name, intent, key):
    require(intent == "probe" or not probe_only(slot, release), "adoption_blocked",
            blockers=["probe_only"])
    if "data_service" in slot:
        from providers import data_service
        return data_service.action(site, slot, dep, release, name, intent)
    spec = release["spec"]
    if "compose" in spec:
        roll = spec["compose"]
        root = root_for(site, release)
        args = composition(root, roll)
        if intent == "stop":
            command([*args, "stop", name])
        elif intent == "undeploy":
            command([*args, "rm", "-s", "-f", name])
        else:
            step = next(s for s in roll["steps"] if s["service"] == name)
            if intent != "probe":
                flags = ["--force-recreate"] if intent == "restart" else []
                command([
                    *args,
                    "up",
                    "-d",
                    "--no-deps",
                    "--no-build",
                    "--pull",
                    "never",
                    "--wait",
                    *flags,
                    name,
                ])
            actual = command([*args, "ps", "-q", name])
            require(
                actual
                and docker("inspect", "-f", "{{.Image}}", actual) == step["image"],
                "wrong_image",
            )
            probe(step["url"], slot.get("wait", 15))
        return
    unit = spec["document"]["units"][name]
    conf = slot["units"][name]
    require("observation" not in conf, "adoption_blocked")
    files = slot.get("_binding_files", {}).get(name, {})
    artifact = release["artifacts"][unit["artifact"]]
    if "managed_compose" in conf:
        from providers import managed_compose
        require(unit["provider"] == "docker" and set(conf) == {"provider", "managed_compose"}
                and spec["sequence"] == [name] and dep.get("replicas", 1) == 1
                and not files, "topology_changed")
        managed_compose.action(conf["managed_compose"], name, artifact, intent, key)
    elif unit["provider"] == "docker" and "members" in conf:
        from providers import replicas
        replicas.action(site, dep, name, conf, intent, artifact, _shape(spec["document"], name))
    elif unit["provider"] == "docker":
        from providers import state_mounts
        cname = docker_name(dep["deployment"], name)
        row = current(cname)
        mounts = {"/run/loom/" + key: (str(source), False) for key, source in files.items()}
        entries = state_mounts.layout(dep, name, conf, mounts)
        if entries and row:
            state_mounts.verify(entries, row, mounts)
        if intent == "stop":
            if row and row["State"]["Running"]:
                docker("stop", cname)
            return
        if intent == "undeploy":
            if row:
                _discard_container(row, entries)
            return
        private = conf.get("healthcheck") == "docker"
        network_args = _private_docker(conf) if private else [
            "-p", "127.0.0.1:%d:%d" % (conf["port"], conf["container_port"])]
        if intent != "probe":
            if private:
                _private_network(conf, row)
                if "health_argv" not in conf and (not row or row["Image"] != artifact):
                    test = docker("image", "inspect", "--format",
                                  "{{if .Config.Healthcheck}}{{json .Config.Healthcheck.Test}}{{end}}", artifact)
                    health_test = test and loads(test)
                    require(health_test and health_test[0] in ("CMD", "CMD-SHELL"), "probe_missing")
            state_mounts.prepare(entries, row, mounts,
                                 initial=intent == "apply" and dep.get("state") == "new")
            if row and row["Image"] != artifact:
                _discard_container(row, entries)
                row = None
            if not row:
                flags = state_mounts.flags(entries)
                for alias, source in files.items():
                    target = "/run/loom/" + alias
                    flags.extend(("--mount", f"type=bind,source={source},target={target},readonly",
                                  "--env", f"{alias.upper()}_FILE={target}"))
                docker(
                    "run",
                    "-d",
                    "--name",
                    cname,
                    "--label",
                    "loom.deployment=" + cname,
                    "--security-opt",
                    "no-new-privileges",
                    "--pull",
                    "never",
                    *network_args, *flags, artifact,
                )
            elif intent == "restart":
                docker("restart", cname)
            elif not row["State"]["Running"]:
                docker("start", cname)
        row = current(cname)
        require(
            row and row["State"]["Running"] and row["Image"] == artifact, "wrong_image"
        )
        if private:
            row = private_ready(conf, cname, row, slot.get("wait", 12))
        if entries:
            state_mounts.verify(entries, row, mounts)
        if not private:
            probe(conf["url"], slot.get("wait", 12))
    elif unit["provider"] == "oic" and conf.get("local"):
        from providers import local_bundle, local_oic, official_apps
        item = spec["document"]["artifacts"][unit["artifact"]]
        require(artifact == item["version"], "package_changed")
        if "local_service" in slot:
            official_apps.before_action(site, slot, dep, release, intent)
        if item["package"].startswith("bundle:"):
            local_bundle.reconcile(conf, intent, item["package"], artifact)
        else:
            rollout = local_oic.rollout_policy(slot, dep, intent, key)
            local_oic.reconcile(conf, intent, item["package"], artifact, rollout=rollout)
        if "local_service" in slot and intent not in ("stop", "undeploy"):
            official_apps.check_ready(slot)
    elif unit["provider"] == "oic" and conf.get("url"):
        item = spec["document"]["artifacts"][unit["artifact"]]
        oic.reconcile(conf, intent, item["package"], artifact)
    else:
        adapter(
            conf,
            intent,
            dict(
                unit=name,
                operation=key,
                deployment=dep["deployment"],
                bindings=dep["bindings"],
                **({"binding_files": files} if files else {}),
                artifact=artifact,
                replicas=dep.get("replicas", 1),
            ),
        )
    if intent not in ("stop", "undeploy"):
        verify(slot, unit.get("ready", []))


def verify(slot, names):
    for name in names:
        probe(slot["checks"][name], slot.get("wait", 12))


def backup(site, slot, dep, data, store, backup_id):
    base = Path(slot["data"][data]).resolve(strict=True)
    require(base.is_dir() and not store.resolve().is_relative_to(base), "invalid_path")
    before = snapshot(base)
    dst = store / backup_id
    shutil.copytree(base, dst, symlinks=True)
    require(snapshot(dst) == before == snapshot(base), "backup_inconsistent")
    return dict(
        backup_id=backup_id,
        deployment=dep["deployment"],
        data=data,
        digest=before,
        release_id=dep["release_id"],
        verified=True,
    )


def restore(slot, record, mode, store, ref):
    source = store / record["backup_id"]
    require(snapshot(source) == record["digest"], "backup_changed")
    if mode == "new":
        dst = store.parent / "isolated" / ref
        shutil.copytree(source, dst, symlinks=True)
        require(snapshot(dst) == record["digest"], "restore_failed")
        return
    live = Path(slot["data"][record["data"]]).resolve(strict=True)
    temp = live.with_name(".restoring-" + ref)
    keep = live.with_name(".retained-" + ref)
    shutil.copytree(source, temp, symlinks=True)
    require(snapshot(temp) == record["digest"], "restore_failed")
    live.rename(keep)
    try:
        temp.rename(live)
    except BaseException:
        keep.rename(live)
        raise
