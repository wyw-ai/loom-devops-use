"""Run the cluster on an existing, operator-managed PostgreSQL site.

The native host is installed separately from the updatable manager. No credential
generation, new site, Docker network changes, or bootstrap grants on this path.
"""
from contextlib import closing
from functools import partial
import hashlib
import os
from pathlib import Path
import signal
import sys

from host import catalog, cluster, main
from host.edge import Edge
from manager import fabric
from manager.state import Store
from sdk.contract import compact, label, require
from start import lock, read, save

APPLICATION = "devops-manager"


def register(home, version, artifact, *, site):
    """Append only to a pre-authorized native slot. Never expand access on import."""
    path = site / "site.json"
    require(path.resolve() == path, "invalid_path")
    with lock(home / ".catalog.lock"):
        config = read(path)
        src = config.get("sources", {}).get("devops", {})
        slot = config.get("environments", {}).get("local", {}).get("slots", {}).get("manager", {})
        require(slot.get("project") == APPLICATION and src.get("project") == APPLICATION
                and not src.get("github") and not src.get("format"), "self_slot_conflict")
        revisions = src["revisions"]
        descriptor = catalog._source_tree(home, artifact, APPLICATION)
        if version in revisions:
            require(revisions[version] == descriptor, "version_conflict")
            return
        revisions[version] = descriptor
        src["current"] = version
        save(path, config)


def prepare(db, home, actor, bindings, *, configured=None):
    """Read-only check shared by preview and commit. Never create a new store here."""
    nodes = fabric.nodes(configured=configured)
    site = db.base_site()
    envs = site["environments"]
    require(not (home / "cluster.json").exists() and not (home / "enabled").exists()
            and not db.pending() and not db.get("project", APPLICATION, False)
            and not db.get("deployment", catalog.DEPLOYMENT, False), "site_in_use")
    require(set(bindings) == set(envs), "executor_binding_required")
    require("devops" not in site["sources"] and "local" not in envs
            and not any(src["project"] == APPLICATION for src in site["sources"].values()),
            "self_slot_conflict")
    require(actor in site["grants"] and actor != "@local", "unknown_actor")
    require(not site.get("self_deployment_ref"), "already_managed")
    require(not site.get("iterations") and not db.all("iteration_slot"),
            "legacy_iteration_review_required")
    for name, grant in site["grants"].items():
        if name != actor:
            require(not {"*", APPLICATION}.intersection(grant.get("projects", ())),
                    "self_grant_conflict")
    for name, node in bindings.items():
        env = envs[name]
        pool = fabric.executor_pool({"executors": node.split(",")}, configured=nodes)
        if "executor" in env or "executors" in env:
            require(fabric.executor_pool(env, configured=nodes) == pool, "executor_conflict")
        require(not any(s.get("monitor") for s in env.get("slots", {}).values()),
                "legacy_monitor_review_required")
        if "executors" not in env and len(pool) == 1:
            env["executor"] = pool[0]
        else:
            env["executors"] = pool
    argv = [sys.executable, "-I", "-B", str(main.BASE / "host/adapter.py"), str(home),
            catalog.DEPLOYMENT, str(db.path)]
    unit = dict(provider="native", argv=argv, timeout=75)
    site["self_deployment_ref"] = catalog.DEPLOYMENT
    envs["local"] = dict(slots=dict(manager=dict(project=APPLICATION, units=dict(manager=unit))),
                         executors=nodes)
    site["sources"]["devops"] = dict(project=APPLICATION, builder=dict(argv=argv), revisions={})
    for field, value in [("projects", APPLICATION), ("sources", "devops"),
                         ("environments", "local"), ("deployments", catalog.DEPLOYMENT)]:
        allowed = site["grants"][actor].setdefault(field, [])
        if "*" not in allowed and value not in allowed:
            allowed.append(value)
    return site


def database(home):
    site = Path(os.environ["LOOM_NATIVE_SITE"]).resolve()
    require((site / "site.id").is_file() and (site / "site.json").is_file(), "site_missing")
    return Store(site)


def serve_feeds(site, home):
    """Dedicated importer for a host-owned socket, separate from the Managers."""
    import socketserver
    from host.feeds import Handler
    path = home / "feeds.sock"
    require(read(site / "site.json").get("source_socket") == str(path), "source_socket_changed")
    with lock(home / ".feeds.lock"):
        if path.is_socket() and not path.is_symlink():
            path.unlink()
        with socketserver.UnixStreamServer(str(path), Handler) as server:
            server.site, server.home = site, home
            server.serve_forever()


def stage_adoption(db, home, args, data):
    """Use the same checks and immutable package for rehearsal and live registration."""
    site, key, nodes = db.path, str(db.site_id), fabric.nodes()
    actor, version = args[1:3]
    label(version)
    main.validate_archive(data)
    artifact = hashlib.sha256(data).hexdigest()
    bindings = dict(item.split("=", 1) for item in args[3:])
    with lock(home / ".setup.lock"), db.atomic():
        require(len(bindings) == len(args[3:]) and (home / "bus.token").is_file(),
                "invalid_bootstrap")
        config = prepare(db, home, actor, bindings)
        if args[0] == "adopt-with-feed":
            from host.adoption import check_upstream
            upstream = read(home / "upstream.json")
            check_upstream(upstream)
            require(not config.get("source_socket"), "source_socket_conflict")
            config["sources"]["devops"]["upstream"] = upstream
            config["source_socket"] = str(home / "feeds.sock")
        fabric.initialize(db)
        for node in nodes:
            (home / node).mkdir(mode=0o700)
        def install(root, revision, sha):
            src = config["sources"]["devops"]
            src["revisions"][revision] = catalog._source_tree(root, sha, APPLICATION)
            if args[0] == "adopt-with-feed":
                provenance = read(home / "origin.json")
                require(provenance["origin"]["sha256"] == sha, "source_changed")
                src["revisions"][revision].update(provenance)
            src["current"] = revision
        main.stage(home, version, artifact, data, install=install)
        save(home / "cluster.json", dict(site=key, initial=artifact, nodes=nodes,
                                        actor=actor, version=version))
        save(site / "site.json", config)
    return dict(site=key, artifact=artifact, state="staged")


def run(args):
    os.umask(0o077)
    if args == ["edge"]:
        with Edge(("127.0.0.1", int(os.environ["LOOM_PORT"])), os.environ["LOOM_UPSTREAMS"]) as edge:
            edge.timeout = .25
            signal.signal(signal.SIGTERM, lambda *_: edge.stop.set())
            while not edge.stop.is_set():
                edge.handle_request()
        return
    home = Path(os.environ["LOOM_NATIVE_HOME"]).resolve(strict=True)
    nodes = fabric.nodes()
    with closing(database(home)) as db:
        site = db.path
        key = str(db.site_id)
        if len(args) >= 4 and args[0] in ("adopt", "adopt-with-feed"):
            return stage_adoption(db, home, args, sys.stdin.buffer.read(main.LIMIT + 1))
        config = read(home / "cluster.json")
        require(config["site"] == key and config["nodes"] == nodes, "cluster_identity_changed")
        if args == ["feeds"]:
            return serve_feeds(site, home)
        if args == ["activate"]:
            with db.atomic():
                require(all(o.get("deployment") == catalog.DEPLOYMENT
                            for o in db.pending().values()), "site_in_use")
                op = catalog.claim(db, config["version"], actor=config["actor"], application=APPLICATION)
            save(home / "enabled", key)
            return dict(operation_id=op)
        if len(args) == 2 and args[0] == "stage":
            data = sys.stdin.buffer.read(main.LIMIT + 1)
            return main.stage(home, args[1], hashlib.sha256(data).hexdigest(), data,
                              install=partial(register, site=site))
    node = os.environ["LOOM_NODE"]
    require(node in nodes and (home / node).is_dir(), "unregistered_target")
    if args == ["serve"]:
        cluster.serve(home, database, partial(main.command, site=site), main.Supervisor,
                      int(os.environ["LOOM_PORT"]), bind="127.0.0.1", local=home / node)
    elif args == ["executor"]:
        cluster.execute(home, database, local=home / node, binary=str(main.BASE / "loom-devops-bus"))
    else:
        raise ValueError("expected adopt, activate, stage, serve, executor or edge")


if __name__ == "__main__":
    result = run(sys.argv[1:])
    if result:
        print(compact(result))
