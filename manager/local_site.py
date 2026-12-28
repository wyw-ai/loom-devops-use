"""Private local supervisor. Only start.py creates the configuration and starts us."""
from contextlib import ExitStack, closing
import errno
import os
from pathlib import Path
import secrets
import signal
import sys
from urllib.parse import urlsplit

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from manager.example_app import example, started
from manager.local_pg import local_database
from manager.plan import deployment_ref
from manager.state import Store
from sdk.contract import Refusal, require
from start import CONFIG, EXTERNAL, GRANT, RUN, TOKEN, edge_grant, lock, read, save
from web.server import serve, server_at

CONSOLE = "LOOM_DEVOPS_LOCAL_CONSOLE"
AGENT = "LOOM_DEVOPS_LOCAL_AGENT"


def bootstrap(home, cfg, db, stack, port):
    token = home / TOKEN
    path = db.path / "site.json"
    sample = None
    edge = cfg.get("edge")
    if cfg["initialized"]:
        require(str(db.site_id) == cfg["site_id"], "site_identity_changed")
    else:
        # Resume an interrupted first start without rotating a credential or
        # rewriting a site file. The home was checked as empty by the launcher.
        if not token.exists():
            save(token, secrets.token_hex(32))
        if not (home / GRANT).exists():
            save(home / GRANT, secrets.token_hex(32))
        if not path.exists():
            sources, slots = example(home, ingress=bool(edge)) if cfg["example"] else ({}, {})
            actions = ("discover status history get_operation diagnose preflight save_project "
                       "build publish share_artifact deploy rollback change_runtime undeploy healthcheck manage_hosts").split()
            operator = dict(token_env=CONSOLE, actions=actions, approvals=actions,
                            projects=["hello"] if sources else [], sources=list(sources),
                            deployments=[deployment_ref("local", "web")] if slots else [], environments=["local"],
                            intents=["start", "stop", "restart"])
            agent = dict(operator, token_env=AGENT)
            site = dict(version=1, sources=sources, grants={"operator": operator, "agent": agent},
                        environments={"local": dict(slots=slots)})
            if edge:
                cfg["port"] = port
                require(port not in edge["ports"] and port != edge["control_port"], "edge_port_denied")
                if edge["loopback_only"]:
                    edge["manager_url"] = f"http://127.0.0.1:{port}"
                reserved = set(edge["reserved_ports"]) | {port}
                if slots:
                    sample = stack.enter_context(started(home))
                    backend = urlsplit(sample).port
                    require(backend not in edge["ports"] and backend != edge["control_port"], "edge_port_denied")
                    slots["web"]["units"]["web"]["port"] = backend
                    reserved.add(backend)
                edge["reserved_ports"] = sorted(reserved)
                site["edge_control"] = edge
                site["grants"] = dict(operator=edge_grant(operator, operator=True), agent=edge_grant(agent))
                save(home / CONFIG, cfg)
            save(path, site)
        cfg.update(initialized=True, site_id=str(db.site_id))
        save(home / CONFIG, cfg)
    for name, file in ((CONSOLE, TOKEN), (AGENT, GRANT)):
        key = (home / file).read_text(encoding="ascii").strip()
        require(len(key) >= 24, "site_incomplete")
        os.environ[name] = key
    require(os.environ[CONSOLE] != os.environ[AGENT], "site_incomplete")
    site = db.base_site()
    if cfg["example"] and sample is None:
        slot = site["environments"]["local"]["slots"].get("web", {})
        backend = slot.get("units", {}).get("web", {}).get("port", 0) if edge else 0
        sample = stack.enter_context(started(home, backend))
    conf = site.get("edge_control")
    network = (dict(manager_url=conf["manager_url"], ports=conf.get("ports", [80, 443]),
                    loopback_only=bool(conf.get("loopback_only"))) if conf else None)
    return sample, network


def bind(db, port):
    try:
        return server_at(db, 8850 if port is None else port)
    except OSError as exc:
        if port is None and (exc.errno in (errno.EADDRINUSE, errno.EACCES)
                             or getattr(exc, "winerror", None) in (10048, 10013)):
            return server_at(db, 0)
        raise Refusal("port_busy") from None


def supervise(home, instance):
    cfg = read(home / CONFIG)
    if cfg["initialized"]:
        require(all((home / name).is_file() for name in ("site/site.id", "site/site.json", TOKEN, GRANT)),
                "site_incomplete")
        require(cfg["external"] or (home / "pg/owner.json").is_file(), "site_incomplete")
    with ExitStack() as stack:
        url = (os.environ.pop(EXTERNAL) if cfg["external"] else
               stack.enter_context(local_database(home, Path(cfg["bin_dir"]))))
        db = stack.enter_context(closing(Store(home / "site", _url=url)))
        server = stack.enter_context(bind(db, cfg["port"]))
        sample, network = bootstrap(home, cfg, db, stack, server.server_port)
        server.instance = instance
        stop = home / "stop"
        quitting = False

        def shutdown(*_):
            nonlocal quitting
            quitting = True

        def stopping():
            return quitting or (stop.exists() and stop.read_text(encoding="ascii") == instance)

        signal.signal(signal.SIGTERM, shutdown)
        save(home / RUN, dict(instance=instance, site_id=str(db.site_id), port=server.server_port,
                             edge_control=network,
                             database="external" if cfg["external"] else "local",
                             example_port=urlsplit(sample).port if sample else None))
        try:
            serve(db, server.server_port, server=server, stopping=stopping)
        finally:
            (home / RUN).unlink(missing_ok=True)



if __name__ == "__main__":
    if os.name != "nt":
        os.umask(0o077)
    home = Path(sys.argv[1]).resolve()
    with lock(home / ".service.lock"):
        try:
            supervise(home, sys.argv[2])
            (home / "stop").unlink(missing_ok=True)
        except Exception as exc:
            # Never persist exception text, command lines, database URLs or passwords.
            code = exc.code if isinstance(exc, Refusal) else (
                "database_unavailable" if isinstance(exc, psycopg.Error) else "manager_start_failed")
            save(home / "failure.json", dict(code=code))
            sys.exit(1)
