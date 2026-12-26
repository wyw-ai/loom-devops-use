"""Read-only, scoped observations for a single configured DevOps installation."""
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

from manager.sources import describe
from sdk.contract import digest, label, loads, require, Refusal


def docker(*args, timeout=12, env=None):
    if env is None:
        env = {k: os.environ[k] for k in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if k in os.environ}
        args = ("--host=unix:///var/run/docker.sock", *args)
    try:
        result = subprocess.run(["docker", *args], capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=timeout, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal("docker_unavailable") from None
    require(result.returncode == 0, "docker_command_failed")
    return result.stdout.decode("utf8").strip()


def project_name(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", value),
            "invalid_compose_scope")
    return value


def containers(project):
    # Docker performs the project filter. Do not collect environment, mounts or argv.
    key = "com.docker.compose.project"
    lines = docker("ps", "-a", "--no-trunc", "--filter", f"label={key}={project_name(project)}",
                   "--format", "{{.ID}}").splitlines()
    require(len(lines) <= 256, "inventory_scope_too_large")
    if not lines:
        return []
    require(all(re.fullmatch("[0-9a-f]{64}", x) for x in lines), "inventory_changed")
    fields = [".Id", ".Image", ".State.Status", 'index .Config.Labels "com.docker.compose.project"',
              'index .Config.Labels "com.docker.compose.service"']
    fmt = "[" + ",".join("{{json (" + f + ")}}" for f in fields) + "]"
    matches = docker("inspect", "--type", "container", "--format", fmt, *sorted(lines))
    result = []
    for line in matches.splitlines():
        ident, image, status, owner, service = json.loads(line)
        require(ident in lines and owner == project and re.fullmatch("sha256:[a-f0-9]{64}", image),
                "inventory_changed")
        result.append(dict(container_id=ident, image=image, status=label(status),
                           project=project, service=label(service), ownership="observed"))
    require(len(result) == len(lines), "inventory_changed")
    return result


def health(port):
    require(type(port) is int and 0 < port < 65536, "invalid_port")
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        client.request("GET", "/health")
        response = client.getresponse()
        if response.status == 200:
            data = loads(response.read(8192))
            if data.get("status") == "ok" and isinstance(data.get("release"), str):
                return dict(health="ok", release=label(data["release"]))
    except (ValueError, OSError, http.client.HTTPException, AttributeError, Refusal):
        pass
    finally:
        client.close()
    return dict(health="unverified")


def records(root):
    # Never open Store in discovery: its constructor may initialize an empty database.
    import psycopg
    require(root.is_absolute() and root.resolve() == root, "invalid_system_root")
    for key in ("site.id", "site.json"):
        path = root / key
        require(path.is_file() and not path.is_symlink(), "identity_missing")
    ident = uuid.UUID((root / "site.id").read_text("ascii").strip())
    config = loads((root / "site.json").read_bytes())
    require(os.environ.get("LOOM_DEVOPS_DATABASE_URL"), "database_url_required")
    try:
        with psycopg.connect(os.environ["LOOM_DEVOPS_DATABASE_URL"], connect_timeout=5,
                             options="-c default_transaction_read_only=on -c statement_timeout=5000") as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            require(db.execute("SELECT 1 FROM loom_devops.sites WHERE id=%s", (ident,)).fetchone(),
                    "identity_mismatch")
            rows = db.execute(
                """SELECT kind,id,data->>'project',data->>'source',data->>'release_id',
                   data->>'revision',data->>'state',data->>'health',data->>'status',
                   CASE WHEN kind='release' THEN data->'artifacts'->>'manager' END
                   FROM loom_devops.documents WHERE site_id=%s AND
                   (kind IN ('deployment','project','release') OR
                    (kind='operation' AND data->>'status' NOT IN ('succeeded','failed')))
                   ORDER BY kind,id""", (ident,)).fetchall()
    except psycopg.Error:
        raise Refusal("database_unavailable") from None
    return str(ident), config, rows


def profile(cfg):
    """Public facts and a private comparison digest. No inferred right to mutate."""
    scopes = sorted(set(cfg.get("inventory_projects", [])) | ({cfg["project"]} if cfg.get("project") else set()))
    runtime = [item for project in scopes for item in containers(project)]
    probe = health(cfg["port"])
    view = dict(runtime=probe, containers=len(runtime) if scopes else None, applications=0, deployments=0,
                releases=0, pending=0, unbound_sources=0,
                coverage=dict(compose_projects=scopes, scope="delegated_only",
                              hint="只统计授权范围，未检查的资源显示为空。不能据此断定整台设备没有业务。"))
    if cfg.get("mode") == "initialize":
        require(not cfg.get("site"), "invalid_initialization")
        view["state"] = "occupied" if runtime or probe["health"] == "ok" else "uninitialized"
        if runtime and probe["health"] == "ok":
            from host.bootstrap import managed
            verified = managed(cfg, runtime, probe)
            if verified:
                view.update(verified)
                view["unbound_sources"] = None
                view["coverage"]["hint"] = "清单仅列受管 Compose 运行对象。请向管理器查询完整应用与来源。"
        return view, runtime, digest([view, runtime])
    ident, config, rows = records(Path(cfg["site"]))
    require(config.get("version") == 1, "invalid_site")
    sources = config.get("sources", {})
    own = config.get("self_deployment_ref")
    projects, deployments, releases = [], [], {}
    for kind, key, project, source, release, revision, state, current_health, status, artifact in rows:
        if kind == "project":
            src = sources.get(source, {})
            mode = describe(src)["mode"] if src.get("project") == key else "unbound"
            projects.append(dict(application=label(key), update_source=mode))
            view["unbound_sources"] += int(mode == "unbound")
        if kind == "deployment":
            deployments.append(dict(application=label(project), deployment=label(key),
                                    release_id=label(release) if release else None,
                                    state=label(state or "unknown"), health=label(current_health or "unknown")))
        if kind == "operation":
            view["pending"] += 1
        if kind == "release":
            view["releases"] += 1
            if artifact and re.fullmatch("[a-f0-9]{64}", artifact):
                releases[key] = (project, artifact)
    view.update(applications=len(projects), deployments=len(deployments), state="legacy")
    if own:
        view.update(state="incomplete", self_deployment=label(own))
        current = next((d for d in deployments if d["deployment"] == own), None)
        if current and current["release_id"] in releases:
            project, artifact = releases[current["release_id"]]
            if current["application"] == project and sources.get("devops", {}).get("project") == project:
                view.update(release_id=current["release_id"], expected_artifact=artifact,
                            state="managed" if probe.get("release") == artifact else "unverified")
                view["update_source"] = describe(sources["devops"])["mode"]
    evidence = cfg.get("owners", {})
    for item in runtime:
        owner = evidence.get(item["container_id"])
        if owner and owner.get("image") == item["image"] and any(
            x["deployment"] == owner.get("deployment") for x in deployments
        ):
            item.update(ownership="verified", deployment=owner["deployment"])
    return view, projects + deployments + runtime, digest([ident, config, rows, runtime, probe])
