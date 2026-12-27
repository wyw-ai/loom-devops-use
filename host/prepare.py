"""Prepare an independent, local DevOps host from a verified release. Default is read-only."""
import argparse
from contextlib import closing
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

BASE = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(BASE))

from sdk.contract import Refusal, compact, digest, fields, label, loads, require
from start import save


def _file(path, limit):
    require(path.is_absolute() and path.resolve() == path and path.is_file()
            and path.stat().st_size <= limit, "invalid_local_file")
    with path.open("rb") as stream:
        body = stream.read(limit + 1)
    require(len(body) <= limit, "invalid_local_file")
    return body


def verify_kit(archive, expected):
    """Compare the extracted, independently installed host with the administrator's pin."""
    require(isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected)
            and hashlib.sha256(_file(archive, 192 << 20)).hexdigest() == expected,
            "host_digest_mismatch")
    with ZipFile(archive) as z:
        names = set(z.namelist())
        require(len(names) == len(z.infolist()) <= 512
                and sum(f.file_size for f in z.infolist()) <= 320 << 20, "invalid_host_archive")
        require({"host/prepare.py", "host/lifecycle.py", "Dockerfile.cluster", "compose.cluster.yaml",
                 "app/app.yaml", "dist/manager.zip", "dist/source.json", "host-release.json",
                 "bridge/offline/loom-devops-bus"} <= names, "incomplete_host_archive")
        for key in names:
            require(re.fullmatch("[A-Za-z0-9_./-]+", key) and
                    not any(p in ("", ".", "..") for p in key.split("/")), "invalid_host_archive")
            require(_file(BASE / key, 128 << 20) == z.read(key), "extracted_host_changed")
        for entry in BASE.rglob("*"):
            require(not entry.is_symlink() and (entry.is_dir() or entry.relative_to(BASE).as_posix() in names),
                    "unexpected_host_file")
        release = loads(z.read("host-release.json"))
        manager = loads(z.read("dist/source.json"))
        body = z.read("dist/manager.zip")
        require(manager.get("schema") == 1 and manager["commit"] == release["commit"]
                and re.fullmatch("[0-9a-f]{40}", release["commit"])
                and manager["platform"] == "linux/amd64" and manager["artifact"] == "manager.zip"
                and manager["size"] == len(body) and manager["sha256"] == release["manager_sha256"]
                == hashlib.sha256(body).hexdigest() and release["bus_sha256"] ==
                hashlib.sha256(z.read("bridge/offline/loom-devops-bus")).hexdigest(), "wrong_release")
        label(release["version"])
        return dict(release, repository=manager["repository"])


def _assignment(access, mode):
    from sdk.generate import TOOLS
    fields(access, "instance_ref identity actions", "intent ois_instance_id")
    ref = label(access["instance_ref"])
    identity = access["identity"]
    require(isinstance(identity, str) and len(identity) <= 512
            and re.fullmatch(r"(?:connection:[A-Za-z0-9_-]+:)?(?:paired:[A-Za-z0-9_.-]+:"
                             + re.escape(ref) + r"|consumer:" + re.escape(ref) + r":[A-Za-z0-9_.-]+)",
                             identity), "invalid_consumer_binding")
    actions = access["actions"]
    require(isinstance(actions, list) and len(actions) == len(set(actions)) and
            "inspect" in actions and set(actions) <= set(TOOLS), "invalid_consumer_actions")
    intent = access.get("intent")
    if intent is not None:
        require(intent == ("initialize" if mode == "initialize" else "adopt_system")
                and {"options","preview","apply","get_operation"} <= set(actions), "invalid_host_authority")
    return sorted(set(actions) & ({"inspect", "history", "options", "preview", "apply", "get_operation"}
                                  if intent else {"inspect","history"}))


def _recipe(path):
    from host.lifecycle import private
    require(path.parent.resolve() == path.parent and not path.parent.is_relative_to(BASE), "private_directory_required")
    if os.name != "nt":
        info = path.parent.stat()
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "private_directory_required")
    request = loads(_file(private(path), 65536))
    fields(request, "version archive sha256 host_port access target")
    require(request["version"] == 1, "invalid_host_request")
    mode = request["target"]["mode"]
    require(mode in ("initialize", "adopt"), "invalid_host_request")
    access = request["access"]
    if "publication_file" in access:
        from host.oi_binding import checked_publication
        fields(access, "publication_file actions", "intent")
        receipt = checked_publication(_file(private(access.pop("publication_file")), 65536), planned=True)
        access.update(instance_ref=receipt["instance_ref"], identity=receipt["expected_identity"],
                      ois_instance_id=receipt["instance_id"])
    else:
        fields(access, "instance_ref identity actions", "intent")
    common = "mode port agent_grant_file"
    if mode == "adopt" and not request["access"].get("intent"):
        fields(request["target"], common + " actor site", "project grant_env")
        require(set(request["access"]["actions"]) <= {"inspect","history","docs"}, "read_only_attachment")
    elif mode == "initialize":
        common += " project"
        fields(request["target"], common + " empty_project pg_image redis_image", "nodes runtime_image upstream")
    else:
        fields(request["target"], common + " project actor container ports home site bindings",
               "service nodes mounts grant_env inventory_projects allow_management_pause "
               "register_self_for runtime_image upstream")
    actions = _assignment(request["access"], mode)
    return request, actions


def _target(request, release):
    from host.adoption import check_upstream
    from host.inventory import project_name
    src = dict(kind="github_release", repository=release["repository"], artifact="manager.zip",
               ref="main", manager=True)
    cfg = dict(request["target"])
    if "project" in cfg:
        project_name(cfg["project"])
    cfg.setdefault("upstream", src)
    check_upstream(cfg["upstream"])
    require(all(cfg["upstream"].get(k) == v for k,v in src.items())
            and cfg["upstream"].get("pin", release["commit"]) == release["commit"],
            "wrong_release_source")
    cfg.update(version=release["version"], sha256=release["manager_sha256"])
    if cfg["mode"] == "adopt":
        cfg.update(package=str(BASE / "dist/manager.zip"))
        cfg.setdefault("allow_management_pause", False)
        require(cfg.get("register_self_for", cfg["actor"]) == cfg["actor"], "invalid_host_authority")
    ports = [request["host_port"], cfg["port"], *cfg.get("ports", [])]
    require(len(set(ports)) == len(ports) and
            all(type(p) is int and 1024 <= p <= 65535 for p in ports), "invalid_port")
    return cfg


def _legacy(cfg, token, out, *, observe_only):
    """Read existing authority. Never create an identity from an absent/damaged database."""
    from host import adoption, inventory
    from host.adoption_docker import Docker
    site = Path(cfg["site"])
    require(not out.is_relative_to(site), "invalid_adoption_root")
    view, _, snapshot = inventory.profile(cfg)
    require(observe_only or (view["state"] in ("legacy", "managed") and view["runtime"]["health"] == "ok"),
            "source_health_unverified")
    with closing(adoption._open(site)) as db:
        bound = db.base_site()["grants"].get(cfg["actor"], {})
        name = bound.get("token_env")
        require(isinstance(name, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,126}", name)
                and name not in ("LOOM_DEVOPS_DATABASE_URL", "LOOM_BUS_REDIS", "LOOM_RESTORE_DATABASE_URL")
                and (name.startswith("LOOM_DEVOPS_") or name in cfg.get("grant_env", []))
                and hmac.compare_digest(token.encode(), os.environ.get(name, "").encode()),
                "existing_manager_grant_required")
        if observe_only:
            return snapshot, ["read_only"]
        if view["state"] == "managed":
            return snapshot, ["already_managed"]
        home = Path(cfg["home"])
        require(not home.is_relative_to(out) and not out.is_relative_to(home)
                and not home.is_relative_to(BASE), "invalid_adoption_root")
        adoption._paths(cfg)
        require(not view["pending"], "operations_pending")
        engine = Docker(cfg)
        with db.db.transaction():
            db.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            baseline = adoption._baseline(db, cfg, engine)
        evidence = engine.observe()
    conditions = []
    if not os.getenv("LOOM_RESTORE_DATABASE_URL"):
        conditions.append("restore_database_required")
    if not os.getenv("LOOM_BUS_REDIS"):
        conditions.append("bus_redis_required")
    if cfg.get("allow_management_pause") is not True:
        conditions.append("management_window_required")
    return digest([snapshot, baseline, evidence]), conditions


def plan(path):
    from host import bootstrap
    from host.adoption_docker import free
    request, actions = _recipe(path)
    release = verify_kit(Path(request["archive"]), request["sha256"])
    cfg = _target(request, release)
    out = path.parent / "prepared"
    require(not out.exists() and not out.is_symlink(), "already_prepared")
    free(request["host_port"])
    token = bootstrap.agent_grant(cfg)
    only = cfg["mode"] == "adopt" and not request["access"].get("intent")
    engine = None
    if not only or cfg.get("project"):
        engine = bootstrap._cli("info", "--format", "{{.ID}} {{.OSType}} {{.Architecture}}")
        require(re.fullmatch(r"[\w:-]+ linux (?:x86_64|amd64)", engine), "linux_amd64_docker_required")
    if "runtime_image" not in cfg and not only:
        # Building is a separate explicit operation. Its result never activates a Manager.
        return dict(state="build_required", code="runtime_image_required", next="build",
                    commit=release["commit"], manager_sha256=release["manager_sha256"],
                    fingerprint=digest([request, release, engine, token])), release
    if cfg["mode"] == "initialize":
        evidence = bootstrap.preflight(cfg)["fingerprint"]
        conditions = []
    else:
        evidence, conditions = _legacy(cfg, token, out, observe_only=only)
    access = dict(request["access"])
    intent = access.pop("intent", None)
    key = str(out / "host.token")
    rule = dict(token_file=key, actions=actions, intents=[intent] if intent else [])
    control = dict(version=1, port=request["host_port"], target=cfg, callers=dict(operator=rule))
    access.update(grant_file=cfg["agent_grant_file"], host_grant_file=key)
    app = dict(port=cfg["port"], host_port=request["host_port"])
    binding = None
    if "ois_instance_id" in access:
        from host.oi_binding import principal, worker
        ref = access.pop("instance_ref")
        issuer = access.pop("ois_instance_id")
        access.update(principal(ref, access.pop("identity")))
        binding = dict(app, version=1, instance_ref=ref, ois_instance_id=issuer, grants=[access])
        worker.validate_policy(binding)
        app["binding_file"] = str(out / "binding.json")
    else:
        app["allowed_callers"] = [access]
    fingerprint = digest([control, app, binding, engine, request["sha256"], evidence, token])
    view = dict(state="ready", code="ok", mode=cfg["mode"], project=cfg.get("project"),
                commit=release["commit"], manager_sha256=release["manager_sha256"],
                host_actions=actions, intent=intent, handoff=conditions, fingerprint=fingerprint,
                next="prepare_host", stops_current_manager=False)
    return view, (out, control, app, binding, digest(request))


def execute(path, *, apply=None, build=None):
    from host import bootstrap
    view, files = plan(path)
    if apply is None and build is None:
        return view
    require((build is None) != (apply is None)
            and hmac.compare_digest(build or apply or "", view["fingerprint"]), "stale_plan")
    if build is not None:
        require(view["state"] == "build_required", "unexpected_build")
        release = files
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "image"
            bootstrap._cli("build", "--pull=false", "--iidfile", str(output),
                           "--build-arg", "DEVOPS_BUS_SHA256=" + release["bus_sha256"],
                           "-f", str(BASE / "Dockerfile.cluster"), str(BASE), timeout=900)
            image = output.read_text("ascii").strip()
        require(re.fullmatch("sha256:[0-9a-f]{64}", image), "runtime_image_required")
        return dict(state="built", runtime_image=image, next="set_target_runtime_image_and_preview")
    require(view["state"] == "ready" and files, "runtime_image_required")
    out, control, app, binding, source = files
    # A new private directory only. No edits to a prior installation, no service changes.
    with TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp)
        save(stage / "host.token", secrets.token_hex(32))
        save(stage / "policy.json", control)
        save(stage / "oiapp.json", app)
        if binding is not None:
            save(stage / "binding.json", binding)
        save(stage / "prepared.json", dict(request=source, policy=digest(control), app=digest(app)))
        require(not out.exists() and not out.is_symlink(), "already_prepared")
        stage.rename(out)
    return dict(state="prepared", next="serve_and_bind_oiapp", fingerprint=view["fingerprint"],
                stops_current_manager=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--build", metavar="FINGERPRINT")
    group.add_argument("--apply", metavar="FINGERPRINT")
    parser.add_argument("--serve", action="store_true", help="serve a prepared host on loopback")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.serve and not args.apply:
            require(not args.build, "invalid_host_request")
            request, _ = _recipe(args.request)
            verify_kit(Path(request["archive"]), request["sha256"])
            folder = args.request.parent / "prepared"
            receipt = loads(_file(folder / "prepared.json", 2048))
            require(receipt == dict(request=digest(request),
                                    policy=digest(loads(_file(folder / "policy.json", 65536))),
                                    app=digest(loads(_file(folder / "oiapp.json", 65536)))),
                    "prepared_configuration_changed")
        else:
            print(compact(execute(args.request, apply=args.apply, build=args.build)), flush=True)
        if args.serve:
            from host.lifecycle import serve
            serve(args.request.parent / "prepared/policy.json")
    except Exception as exc:
        print(compact(dict(state="blocked",code=exc.code if isinstance(exc,Refusal)
                           else "host_prerequisite_missing")))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
