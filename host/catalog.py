"""Register approved manager packages as immutable native DevOps releases."""

from pathlib import Path
import os
import sys

from host.adapter import verify_package
from manager.interaction import interact
from manager.plan import deployment_ref
from sdk.contract import compact, label, loads, require
from sdk.manifest import inside, snapshot
from start import edge_grant, edge_profile, lock, save

DEPLOYMENT = deployment_ref("local", "manager")


def _grant(actor, *, network=False):
    changes = "save_project build publish deploy rollback manage_hosts".split()
    reads = "discover status history get_operation diagnose preflight healthcheck check_updates".split()
    grant = dict(token_env="LOOM_DEVOPS_LOCAL_" + ("CONSOLE" if actor == "operator" else "AGENT"),
                 actions=reads + changes, approvals=changes, projects=["devops"], sources=["devops"],
                 environments=["local"], deployments=[DEPLOYMENT],
                 audit=["logs", "others"] if actor == "operator" else ["logs"])
    return edge_grant(grant, operator=actor == "operator") if network else grant


def check_network(site, *, runtime=False):
    # Existing operator-managed policy remains the sole source of authority.
    requested = edge_profile(compose=True)
    if requested:
        require(site.get("edge_control", {}).get("manager_url") == requested["manager_url"],
                "configuration_changed")
    if runtime and site.get("edge_control"):
        frpc = Path(site["edge_control"].get("frp_dir", "/opt/loom/frp")) / "frpc"
        require(frpc.is_file() and os.access(frpc, os.X_OK), "edge_frpc_required")


def _source_tree(home, artifact, project="devops"):
    # The source is an immutable manifest pinning a previously imported binary.
    # No archive paths or commands from the package are used in the site policy.
    root = home / "sources" / artifact
    for folder in (root.parent, root, root / "deploy"):
        require(folder.resolve() == folder, "invalid_path")
        folder.mkdir(mode=0o700, exist_ok=True)
    path = root / "deploy/deployment.yaml"
    doc = dict(version=1, project=project,
               artifacts=dict(manager=dict(kind="binary", source="offline",
                                           binary="manager.zip", version=artifact)),
               units=dict(manager=dict(provider="native", artifact="manager")),
               maintenance=dict(on_failure="rollback"))
    if not path.exists():
        save(path, doc)
    require(inside(root, "deploy/deployment.yaml").read_bytes() == compact(doc).encode()
            and set(root.rglob("*")) == {path.parent, path}, "source_changed")
    return dict(path=str(root), digest=snapshot(root), artifact=artifact)


def install(home: Path, version: str, digest: str):
    """Only an operator import can append a revision. Replays never change the default."""
    home = home.resolve()
    label(version)
    verify_package(home, digest)
    path = home / "site/site.json"
    require(path.resolve() == path, "invalid_path")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    argv = [sys.executable, "-I", "-B", str(Path(__file__).with_name("adapter.py").resolve()),
            str(home), DEPLOYMENT]
    builder = dict(argv=argv)
    slot = dict(project="devops", units=dict(manager=dict(provider="native", argv=argv, timeout=75)))
    with lock(home / ".catalog.lock"):
        fresh = not path.exists()
        site = dict(version=1) if fresh else loads(path.read_text(encoding="utf-8-sig"))
        if fresh:
            profile = edge_profile(compose=True)
            if profile:
                site["edge_control"] = profile
        else:
            check_network(site)
        require(site.get("version") == 1, "invalid_site")
        sources = site.setdefault("sources", {})
        grants = site.setdefault("grants", {})
        slots = site.setdefault("environments", {}).setdefault("local", {}).setdefault("slots", {})
        site["self_deployment_ref"] = DEPLOYMENT
        if "devops" not in sources:
            # A later import must never restore a revoked grant or a removed slot.
            for actor in ("operator", "agent"):
                if fresh:
                    grants[actor] = _grant(actor, network=bool(site.get("edge_control")))
            slots.setdefault("manager", slot)
            sources["devops"] = dict(project="devops", builder=builder, revisions={})
        for actor, existing in grants.items():
            if actor not in ("operator", "agent"):
                require(not {"*", "devops"}.intersection(existing.get("projects", [])),
                        "self_grant_conflict")
                continue
            policy = _grant(actor, network=bool(site.get("edge_control")))
            require(existing.get("token_env") == policy["token_env"]
                    and all("*" in v or set(existing.get(k, [])) <= set(v) for k, v in policy.items()
                            if k != "token_env"), "self_grant_conflict")
        require(slots.get("manager") == slot, "self_slot_conflict")
        source = sources["devops"]
        require(source.get("project") == "devops" and source.get("builder") == builder
                and not source.get("github") and not source.get("format"), "self_source_conflict")
        revisions = source["revisions"]
        if version in revisions:
            require(revisions[version]["artifact"] == digest, "version_conflict")
            require(revisions[version] == _source_tree(home, digest), "source_changed")
            return
        revisions[version] = _source_tree(home, digest)
        source["current"] = version
        save(path, site)


def claim(db, version: str, *, actor="agent", application="devops"):
    """Queue the bootstrap through the same plan and journal as subsequent updates."""
    label(version)
    with db.atomic():
        deployed = db.get("deployment", DEPLOYMENT, False)
        if deployed:
            require(deployed["project"] == application and deployed["state"] == "running",
                    "self_deployment_conflict")
            return None
        for key, operation in db.pending().items():
            if operation.get("deployment") == DEPLOYMENT:
                require(operation["actor"] == actor and operation["action"] == "publish"
                        and operation["status"] in ("queued", "running")
                        and db.get("plan", operation["plan_ref"])["args"]["revision"] == version,
                        "self_claim_pending")
                return key
        page = interact(db, actor, "options",
                        dict(intent="launch", application=application, environment="local"))
        choices = [row for row in page["items"]
                   if row["name"] == "manager" and row["source"] == "devops"]
        require(len(choices) == 1 and version in choices[0]["revisions"], "self_claim_unavailable")
        plan = interact(db, actor, "preview", dict(ref=choices[0]["ref"], revision=version))
        require(plan.get("state") == "ready" and plan["approval"] == "approved"
                and plan["target"]["deployment"] == DEPLOYMENT, plan.get("code", "self_claim_blocked"))
        op = interact(db, actor, "apply", dict(plan_ref=plan["plan_ref"], confirm=True))
        return op["operation_id"]
