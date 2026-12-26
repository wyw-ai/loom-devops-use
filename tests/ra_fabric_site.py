"""Disposable DNS, manager and multi-process workload for ra_fabric.py. Loopback only."""
from __future__ import annotations

from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import subprocess
import sys
import threading

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import ra_site

ZONE = "loom.test"
HOST = "app." + ZONE
EDGE = "east"
APP = "firefly"
ENV = "test"
SOURCE = "ci-sunset"
LOOPBACK = "127.0.0.1"


def runtime(root, ports):
    """Only our test site's native adapter may materialize its own verified build."""
    args = json.load(sys.stdin)
    action, digest = args["action"], args["artifact"]
    if action not in {"start", "apply", "probe", "restart", "stop", "undeploy", "scale"}:
        raise ValueError("unsupported operation")
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid artifact")
    path = root / "artifacts" / (digest + ".pyc")
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("untrusted build")
    count = args["replicas"]
    if not 1 <= count <= len(ports):
        raise ValueError("unsupported replica count")
    if action in ("stop", "undeploy"):
        count = 0
    for i, port in enumerate(ports):
        lease = root / f"{port}.live"
        current = ra_site.get(port) if lease.exists() else None
        if i < count and (current or {}).get("artifact") == digest and action != "restart":
            continue
        if action == "probe":
            if i < count or current:
                raise RuntimeError("unexpected replica")
            continue
        if lease.exists():
            lease.unlink()
            ra_site.wait(lambda: not ra_site.get(port), "previous process")
        if i >= count:
            continue
        lease.touch()
        env = {k: v for k, v in os.environ.items()
               if k.upper() in ("WINDIR", "SYSTEMROOT", "PATH", "TMP", "TEMP")}
        # A Windows venv launcher has a different PID from its worker. This
        # stdlib-only build must be started by the interpreter we verify.
        interpreter = sys._base_executable if os.name == "nt" else sys.executable
        with (root / "application.log").open("ab") as log:
            child = subprocess.Popen(
                [interpreter, "-I", "-B", path, str(port), lease, root / "heartbeat"],
                cwd=path.parent, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            result = ra_site.wait(lambda: ra_site.get(port), "start replica")
            if result["pid"] != child.pid or result["artifact"] != digest:
                raise RuntimeError("unexpected listener")
    print('{"ok":true}')


def resolver(stack):
    """A private external authoritative zone. Never modify host DNS or use public DNS."""
    import dns.flags
    import dns.message
    import dns.rcode
    import dns.rdatatype
    import dns.rrset

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            raw, stream = self.request
            query = dns.message.from_wire(raw)
            rr, = query.question
            name = str(rr.name).lower().rstrip(".")
            response = dns.message.make_response(query)
            response.flags |= dns.flags.AA
            if name != ZONE and not name.endswith("." + ZONE):
                response.set_rcode(dns.rcode.NXDOMAIN)
            elif rr.rdtype == dns.rdatatype.A:
                response.answer.append(dns.rrset.from_text(rr.name, 30, "IN", "A", LOOPBACK))
            stream.sendto(response.to_wire(), self.client_address)

    server = stack.enter_context(socketserver.UDPServer((LOOPBACK, 0), Handler))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.shutdown)
    return server.server_address[1]


def resolve(dns_port, host=HOST):
    import dns.message
    import dns.query
    answer = dns.query.udp(dns.message.make_query(host, "A"), LOOPBACK, port=dns_port, timeout=2)
    addresses = [str(value) for rr in answer.answer for value in rr]
    if addresses != [LOOPBACK]:
        raise RuntimeError("unexpected DNS response")
    return addresses[0]


def edge_get(address, port):
    if address != LOOPBACK:
        raise ValueError("only isolated DNS endpoints can be tested")
    with closing(http.client.HTTPConnection(address, port, timeout=2)) as client:
        client.request("GET", "/health", headers={"Host": f"{HOST}:{port}", "Connection": "close"})
        reply = client.getresponse()
        if reply.status != 200:
            raise RuntimeError(f"ingress returned HTTP {reply.status}")
        return json.loads(reply.read(4096))


def free_ports(count):
    ports = []
    while len(ports) < count:
        n = ra_site.port()
        if n not in ports:
            ports.append(n)
    return ports


def tunnel_pair(used):
    for _ in range(100):
        first = 23000 + secrets.randbelow(12000)
        if {first, first + 1}.intersection(used):
            continue
        try:
            with socket.socket() as a, socket.socket() as b:
                a.bind((LOOPBACK, first))
                b.bind((LOOPBACK, first + 1))
                return first
        except OSError:
            continue
    raise RuntimeError("could not allocate tunnel ports")


def setup(root, db, frp, ports, dns_port):
    from manager.plan import deployment_ref
    from sdk.manifest import snapshot
    manager, business, control, *replicas = ports
    app = dict(project=APP, current="v1", revisions={}, builder=dict(argv=[
        sys.executable, "-I", "-B", str(ra_site.HERE), "adapter", str(root), SOURCE]))
    (root / "artifacts").mkdir()
    for rev in ("v1", "v2"):
        dest = root / "sources" / SOURCE / rev
        deploy = dest / "deploy"
        deploy.mkdir(parents=True)
        doc = dict(version=1, project=APP, artifacts=dict(
            app=dict(kind="binary", source="project", build="service.py")),
            units=dict(www=dict(provider="native", artifact="app", ready=["health"])),
            endpoints=dict(web=dict(unit="www", protocol="http", port=8080, health="/health", default=True)),
            maintenance=dict(on_failure="rollback"))
        ra_site.save(deploy / "deployment.yaml", doc)
        report = dict(application=APP, source=SOURCE, version=rev)
        (deploy / "service.py").write_text(
            f"report = {report!r}\ndef health(): return report\n" + ra_site.SERVER, encoding="utf8")
        app["revisions"][rev] = dict(path=str(dest), digest=snapshot(dest))

    members = [dict(name=f"worker-{i+1}", port=p) for i, p in enumerate(replicas)]
    unit = dict(provider="native", members=members, argv=[
        sys.executable, "-I", "-B", str(HERE), "runtime", str(root), *map(str, replicas)])
    slot = dict(project=APP, units=dict(www=unit), max_replicas=len(members),
                checks=dict(health=f"http://{LOOPBACK}:{replicas[0]}/health"))
    actions = "discover status history get_operation diagnose preflight healthcheck save_project build publish deploy rollback change_runtime manage_network set_ingress".split()
    grant = dict(token_env="RA_SITE_GRANT", actions=actions, approvals=actions, projects=[APP],
                 environments=[ENV], deployments=[deployment_ref(ENV, "light")], sources=[SOURCE],
                 intents=["restart", "scale"], edges=[EDGE], zones=[ZONE], endpoints=["web"],
                 domains=[ZONE, "*." + ZONE], audit=["others", "logs"])
    operator = dict(grant, token_env="LAB_OPERATOR", actions=["*"], approvals=["*"])
    edge = dict(manager_url=f"http://{LOOPBACK}:{manager}", bind=LOOPBACK, allow_loopback=True,
                min_port=1024, frp_dir=str(frp), allow_endpoints=["web"], ports=[business],
                tunnel_port_start=tunnel_pair(ports), dns_resolver=f"{LOOPBACK}:{dns_port}")
    ra_site.save(db.path / "site.json", dict(
        version=1, sources={SOURCE: app}, edge_control=edge,
        environments={ENV: dict(slots=dict(light=slot))}, grants=dict(lab=grant, operator=operator)))


def start(stack, root, frp):
    from manager.state import Store
    root.mkdir(mode=0o700)
    ports = free_ports(6)
    dns_port = resolver(stack)
    uri = ra_site.postgres(root, stack)
    db = stack.enter_context(closing(Store(root / "manager", _url=uri)))
    setup(root, db, frp, ports, dns_port)
    grant = root / "grant"
    token = secrets.token_hex(32)
    with os.fdopen(os.open(grant, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as f:
        f.write(token)
    stack.callback(grant.unlink, missing_ok=True)
    stack.callback(ra_site.stop_apps, root)
    heartbeat = root / "heartbeat"
    heartbeat.touch()
    done = threading.Event()

    def keep_alive():
        while not done.wait(2):
            heartbeat.touch()

    threading.Thread(target=keep_alive, daemon=True).start()
    stack.callback(done.set)
    operator = secrets.token_hex(32)
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("PATH", "WINDIR", "SYSTEMROOT", "USERPROFILE", "HOME", "TMP", "TEMP",
                            "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH")}
    env.update(LOOM_DEVOPS_DATABASE_URL=uri, RA_SITE_GRANT=token, LAB_OPERATOR=operator)
    log = stack.enter_context((root / "manager.log").open("ab"))
    proc = subprocess.Popen([sys.executable, "-u", "-B", HERE, "manager", root, str(ports[0])],
                            cwd=ra_site.REPO, stdout=log, stderr=log, env=env)

    def stop_manager():
        (root / "stop").touch()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            ra_site.kill(proc)
            raise

    stack.callback(stop_manager)
    ra_site.wait(lambda: (ra_site.get(ports[0]) or {}).get("status") == "ok", "manager startup")
    return db, ports, dns_port, operator


if __name__ == "__main__":
    if sys.argv[1:2] == ["runtime"]:
        runtime(Path(sys.argv[2]), list(map(int, sys.argv[3:])))
    elif sys.argv[1:2] == ["manager"]:
        from manager.state import Store
        from web.server import serve
        home = Path(sys.argv[2])
        serve(Store(home / "manager"), int(sys.argv[3]), stopping=(home / "stop").exists)
    else:
        raise ValueError("use ra_fabric.py to start a disposable site")
