"""Cold install only. Use the shipped two-pair Compose definition, never a user manifest."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import socket
import stat
import sys
from tempfile import TemporaryDirectory

BASE = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(BASE))

from host import catalog, cluster, feeds, main, native
from host.adoption import check_upstream, _pairs_ready
from host.inventory import containers, docker, health, project_name
from sdk.contract import Refusal, compact, digest, label, loads, require
from start import read, save

COMPOSE = BASE / "compose.cluster.yaml"
SERVICES = {"seed", "db", "redis", "init", "devops-a", "devops-b", "executor-a", "executor-b",
            "edge", "feeds"}
NODES = ["a", "b"]
COMMAND = ["python", "-I", "-B", "/opt/loom/host/bootstrap.py"]
INBOX = "/run/loom-delivery"
GRANT = "/run/secrets/loom-agent"
TAG = "loom.devops.bootstrap"


def _grant(path, *, local):
    try:
        require(path.is_absolute() and path.resolve() == path and "$" not in str(path)
                and path.is_file(), "agent_grant_required")
        if local and os.name != "nt":
            directory = path.parent.stat()
            require(directory.st_uid in (0, os.geteuid()) and not directory.st_mode & 0o077,
                    "private_directory_required")
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "private_file_required")
            if os.name != "nt":
                require(not info.st_mode & 0o077 and (not local or info.st_uid in (0, os.geteuid())),
                        "private_file_required")
            data = stream.read(259)
        require(re.fullmatch(rb"[A-Za-z0-9_-]{32,256}(?:\r?\n)?", data), "invalid_agent_grant")
        return data.strip().decode("ascii")
    except OSError:
        raise Refusal("agent_grant_required") from None


def agent_grant(config):
    """Dedicated Manager grant. Never reuse the system-management or OIS authorization."""
    require(isinstance(config.get("agent_grant_file"), str), "agent_grant_required")
    return _grant(Path(config["agent_grant_file"]), local=True)


def seed(home, keys):
    # Only the root seed job sees the read-only host file. Never export it to
    # the CLI, Compose environment or receipts. Do not overwrite a prior grant.
    require(not any(home.iterdir()) and not any(keys.iterdir()), "project_in_use")
    token = _grant(Path(GRANT), local=False)
    require(digest([os.environ["LOOM_INITIAL_OPERATION"], token]) == os.environ["LOOM_GRANT_PROOF"],
            "agent_grant_changed")
    save(home / "oi.token", token)
    main.seed(home, keys)
    cluster.seed(home)


def _cli(*args, env=None, timeout=12):
    # Never inherit credentials, Compose interpolation/profiles or Docker contexts.
    clean = {k: os.environ[k] for k in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if k in os.environ}
    clean.update(COMPOSE_DISABLE_ENV_FILE="1")
    clean.update(env or {})
    return docker("--host=unix:///var/run/docker.sock", *args, timeout=timeout, env=clean)


def _empty(project):
    for resource in ("container", "network", "volume"):
        flags = ["-a"] if resource == "container" else []
        for selector in ("label=com.docker.compose.project=" + project, "name=^/?" + project + "[_-]"):
            require(not _cli(resource, "ls", *flags, "-q", "--filter", selector), "project_in_use")


def preflight(config):
    project = project_name(config["project"])
    port = config["port"]
    require(config.get("mode") == "initialize" and config.get("empty_project") is True
            and not config.get("site") and not config.get("container")
            and not config.get("inventory_projects") and config.get("nodes", NODES) == NODES,
            "empty_project_required")
    require(type(port) is int and 1024 <= port <= 65535, "invalid_port")
    label(config["version"])
    require(re.fullmatch("[0-9a-f]{64}", config["sha256"]), "invalid_artifact_digest")
    check_upstream(config.get("upstream"))
    token = agent_grant(config)
    folder = config["upstream"].get("inbox")
    if folder:
        require(len(Path(folder).parts) > 2 and "$" not in folder, "invalid_path")
    _empty(project)
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise Refusal("port_in_use") from None
    for key in ("runtime_image", "pg_image", "redis_image"):
        image = config[key]
        require(re.fullmatch("sha256:[0-9a-f]{64}", image)
                and image == _cli("image", "inspect", "--format", "{{.Id}}", image),
                "trusted_image_required")
    engine = _cli("info", "--format", "{{.ID}}")
    require(engine, "docker_unavailable")
    require(_cli("compose", "version", "--short"), "compose_required")
    return dict(state="ready", code="ok", fingerprint=digest(
        [config, engine, hashlib.sha256(COMPOSE.read_bytes()).hexdigest(), token]))


def _override(config, operation):
    # Resolve immutable CI provenance before creating any Docker resource.
    upstream = dict(config["upstream"])
    _, proof, body, sequence = feeds.artifact(upstream)
    require(proof["sha256"] == config["sha256"], "source_changed")
    main.validate_archive(body)
    folder = upstream.get("inbox")
    volumes = ["state:/state"]
    if folder:
        volumes.append(dict(type="bind", source=folder, target=INBOX, read_only=True,
                            bind=dict(create_host_path=False)))
        upstream["inbox"] = INBOX
    receipt = dict(policy=digest(config), operation=label(operation), upstream=upstream,
                   origin=proof, sequence=sequence)
    # Compose interpolation is not a second parser for CI metadata.
    payload = compact(receipt)
    require(len(payload) < 16384 and "$" not in payload, "invalid_delivery")
    services = {key: dict(labels={TAG: receipt["policy"]}) for key in sorted(SERVICES)}
    grant = dict(type="bind", source=config["agent_grant_file"], target=GRANT, read_only=True,
                 bind=dict(create_host_path=False))
    services["seed"].update(entrypoint=COMMAND, command=["seed"], volumes=[grant],
                            environment=dict(LOOM_INITIAL_OPERATION=operation,
                                             LOOM_GRANT_PROOF=digest([operation, agent_grant(config)])))
    services["init"].update(entrypoint=COMMAND, command=["prepare"],
                            environment=dict(LOOM_INITIAL_RECEIPT=payload))
    services["feeds"].update(image=config["runtime_image"], entrypoint=COMMAND, command=["feeds"],
                             restart="unless-stopped", init=True, read_only=True, cap_drop=["ALL"],
                             security_opt=["no-new-privileges:true"], volumes=volumes, tmpfs=["/tmp"],
                             networks=["internal"] if folder else ["internal", "default"],
                             depends_on=dict(init=dict(condition="service_completed_successfully")))
    return dict(services=services)


def prepare(home):
    """Run inside the pinned init image before the normal first publish."""
    receipt = loads(os.environ["LOOM_INITIAL_RECEIPT"])
    require(not (home / "site").exists() and not (home / "cluster.json").exists(), "project_in_use")

    def stage(root, version, sha, package):
        require(receipt["origin"]["sha256"] == sha, "unexpected_release")
        main.stage(root, version, sha, package)
        config = read(root / "site/site.json")
        config["source_socket"] = str(root / "feeds.sock")
        src = config["sources"]["devops"]
        src["upstream"] = receipt["upstream"]
        item = src["revisions"][version]
        item["origin"] = receipt["origin"]
        if receipt["sequence"]:
            item["sequence"] = receipt["sequence"]
        save(root / "site/site.json", config)
        save(root / "bootstrap.json", dict(policy=receipt["policy"], operation=receipt["operation"],
                                           initial=sha))

    cluster.initialize(home, main.database, stage, BASE)


def observe(home):
    """Run inside each pinned Manager. Read existing identity and actual self release only."""
    marker = read(home / "bootstrap.json")
    cluster_id = read(home / "cluster.json")
    require((home / "site/site.id").is_file() and (home / "feeds.sock").is_socket()
            and cluster_id["nodes"] == NODES and marker["initial"] == cluster_id["initial"],
            "cluster_unverified")
    live = main.status(home)["release"]
    with closing(main.database(home)) as db, db.db.transaction():
        db.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        site = db.base_site()
        deployment = db.get("deployment", catalog.DEPLOYMENT)
        release = db.get("release", deployment["release_id"])
        require(str(db.site_id) == cluster_id["site"] and site.get("self_deployment_ref") == catalog.DEPLOYMENT
                and site.get("source_socket") == str(home / "feeds.sock")
                and site["sources"]["devops"].get("upstream", {}).get("manager") is True
                and deployment["state"] == "running" and deployment["health"] == "healthy"
                and deployment["project"] == release["project"] == "devops"
                and release["artifacts"]["manager"] == live and _pairs_ready(db, NODES, live),
                "cluster_unverified")
        counts = dict(db.db.execute(
            "SELECT kind,count(*) FROM loom_devops.documents WHERE site_id=%s "
            "AND kind IN ('project','deployment','release') GROUP BY kind", (db.site_id,)))
        return dict(policy=marker["policy"], operation=marker["operation"], identity=cluster_id["site"],
                    grant_proof=digest([marker["operation"], _grant(home / "oi.token", local=False)]),
                    initial=marker["initial"], artifact=live, release_id=deployment["release_id"],
                    applications=counts["project"], deployments=counts["deployment"],
                    releases=counts["release"], pending=len(db.pending()))


def _verify(config, runtime, probe):
    require(probe.get("health") == "ok", "entry_unverified")
    owned = [c for c in runtime if c["project"] == project_name(config["project"])]
    members = {c["service"]: c for c in owned}
    require(set(members) == SERVICES and len(owned) == len(members)
            and len({c["container_id"] for c in owned}) == len(owned), "cluster_incomplete")
    policy = digest(config)
    ids = []
    for service, c in members.items():
        image = config[{"db": "pg_image", "redis": "redis_image"}.get(service, "runtime_image")]
        require(c["image"] == image and re.fullmatch("[0-9a-f]{64}", c["container_id"])
                and c["status"] == ("exited" if service in ("seed", "init") else "running"),
                "cluster_identity_changed")
        ids.append(c["container_id"])
    owners = _cli("inspect", "--type", "container", "--format",
                  '{{index .Config.Labels "' + TAG + '"}}', *ids).splitlines()
    require(owners == [policy] * len(ids), "cluster_identity_changed")
    ports = _cli("inspect", "--type", "container", "--format",
                 '{{json (index .NetworkSettings.Ports "8850/tcp")}}', members["edge"]["container_id"])
    require(loads(ports) == [dict(HostIp="127.0.0.1", HostPort=str(config["port"]))], "entry_unverified")
    a, b = [loads(_cli("exec", members["devops-" + node]["container_id"], *COMMAND, "observe"))
           for node in NODES]
    require(a == b and a["policy"] == policy and a["initial"] == config["sha256"]
            and a["grant_proof"] == digest([a["operation"], agent_grant(config)])
            and a["artifact"] == probe["release"] and re.fullmatch("[a-f0-9]{64}", a["artifact"]),
            "cluster_unverified")
    return a


def managed(config, runtime, probe):
    if not runtime:
        return None
    try:
        receipt = _verify(config, runtime, probe)
        result = {k: receipt[k] for k in ("applications", "deployments", "releases", "pending")}
        require(all(type(n) is int and n >= 0 for n in result.values()), "cluster_unverified")
        return dict(state="managed", self_deployment=catalog.DEPLOYMENT,
                    release_id=label(receipt["release_id"]), **result)
    except (Refusal, AttributeError, ValueError, TypeError, KeyError):
        return None


def initialize(config, fingerprint, operation, *, progress):
    require(preflight(config)["fingerprint"] == fingerprint, "stale_plan")
    progress("verifying_source")
    override = _override(config, operation)
    env = dict(DEVOPS_PORT=str(config["port"]), DEVOPS_HOST_IMAGE=config["runtime_image"],
               DEVOPS_PG_IMAGE=config["pg_image"], DEVOPS_REDIS_IMAGE=config["redis_image"])
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "override.json"
        save(path, override)
        args = ["compose", "--env-file", os.devnull, "--project-directory", str(BASE),
                "-f", str(COMPOSE), "-f", str(path), "-p", config["project"]]
        require(set(_cli(*args, "config", "--services", env=env).splitlines()) == SERVICES,
                "compose_definition_changed")
        require(preflight(config)["fingerprint"] == fingerprint, "stale_plan")
        progress("creating_cluster")
        _cli(*args, "up", "--no-build", "--pull", "never", "--no-recreate", "--wait",
             "--wait-timeout", "240", timeout=270, env=env)
    progress("checking_cluster")
    receipt = _verify(config, containers(config["project"]), health(config["port"]))
    require(receipt["operation"] == operation and receipt["artifact"] == config["sha256"]
            and receipt["pending"] == 0, "unexpected_release")
    return dict(state="succeeded", code="initialized", release_id=receipt["release_id"])


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["seed"]:
        seed(main.HOME, Path("/keys"))
    elif sys.argv[1:] == ["prepare"]:
        prepare(main.HOME)
    elif sys.argv[1:] == ["feeds"]:
        with closing(main.database(main.HOME)) as db:
            os.environ["LOOM_DEVOPS_DATABASE_URL"] = db._url
        native.serve_feeds(main.HOME / "site", main.HOME)
    elif sys.argv[1:] == ["observe"]:
        print(compact(observe(main.HOME)))
    else:
        raise ValueError("invalid bootstrap role")
