"""Enrollment, site-scoped desired state and independent return-path observations."""
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from manager import units, links as channels, edge_adopt
from manager.links import bind, line_effect, transport_options, occupied as _occupied
from manager.ingress import domain, matches, path
from manager.state import Grant, now
from providers.network import edge_line
from sdk.contract import Refusal, digest, fields, label, require


def desired(db):
    return db.get("network", "desired", False) or dict(edges={}, zones={}, lines={}, routes={}, revision=0)


def allowed(grant, capability):
    return grant.has("actions", capability) and grant.has("approvals", capability)


def check_edge(grant, name):
    require(grant.has("edges", label(name)), "edge_denied")


def _port(port):
    require(type(port) is int and 1 <= port <= 65535, "invalid_port")
    return port


def _client_url(conf):
    url = conf.get("manager_url", "").rstrip("/")
    u = urlsplit(url)
    require(u.hostname and not any((u.username, u.password, u.query, u.fragment, u.path))
            and (u.scheme == "https" or (u.scheme == "http" and
                 u.hostname in ("127.0.0.1", "localhost", "::1") and conf.get("allow_loopback")))
            and re.fullmatch(r"[a-zA-Z0-9.:\[\]/-]+", url), "manager_url_required")
    return url


def choose(net, host):
    zones = [z for z in net["zones"] if host == z or host.endswith("." + z)]
    require(zones, "zone_missing")
    key = max(zones, key=len)
    rules = net["zones"][key]["records"]
    name = host[:-(len(key)+1)] or "@"
    if name not in rules and name != "@":
        name = "*." + name.split(".", 1)[1] if "." in name else "*"
    require(name in rules, "dns_record_missing")
    return key, name, rules[name]


def fqdn(zone, name):
    return zone if name == "@" else name + "." + zone


def _set_record(net, zone, name, targets, grant):
    require(type(targets) is list and 0 < len(targets) <= 16, "missing_edges")
    for target in targets:
        check_edge(grant, target)
        require(target in net["edges"], "unknown_edge")
    require(len(set(targets)) == len(targets), "duplicate_edge")
    require(type(name) is str, "invalid_domain")
    full = domain(fqdn(zone, name))
    require(full == fqdn(zone, name), "invalid_domain")
    item = net["zones"][zone]
    for edge in item["records"].get(name, {}).get("edges", []):
        check_edge(grant, edge)
    item["records"][name] = dict(name=name, edges=sorted(targets))


def permits_route(grant, net, rule):
    if not grant.sees(dict(rule, project=rule["application"])):
        return False
    if not grant.has("endpoints", rule["endpoint"]) or not all(
            grant.has("edges", e) for e in rule["edges"]):
        return False
    host = rule["domain"]
    return not host or (grant.has("zones", choose(net, host)[0])
                        and (grant.has("domains", host) or any(
                            matches(v, host) for v in (grant.data or {}).get("domains", []))))


def _new_route(db, site, grant, net, change, dep, rid, release=None):
    fields(change, "protocol port", "domain edge path policy endpoint cert weights route")
    conf = site["edge_control"]
    key = dep["deployment"]
    grant.approved("set_ingress", dep)
    require(dep["state"] == "running", "not_running")
    proto, port = change["protocol"], _port(change["port"])
    require(proto in ("http", "https", "websocket", "tcp", "udp"), "invalid_protocol")
    require(port in conf.get("ports", [80, 443]) and port not in conf.get("reserved_ports", []),
            "listener_denied")
    raw = proto in ("tcp", "udp")
    host = domain(change["domain"]) if change.get("domain") else ""
    require(bool(host) != bool(change.get("edge")), "choose_domain_or_edge")
    if host:
        zone, _, rule = choose(net, host)
        require(grant.has("zones", zone) and (grant.has("domains", host) or
                any(matches(p, host) for p in (grant.data or {}).get("domains", []))), "domain_denied")
        targets = rule["edges"]
    else:
        targets = [label(change["edge"])]
    for edge in targets:
        check_edge(grant, edge)
        require(edge in net["edges"], "unknown_edge")
    if release is None:
        release = db.get("release", dep["release_id"])
    eps = units.endpoints(site, dep, release)
    default = [k for k, v in eps.items() if v.get("default") or len(eps) == 1]
    ep = change.get("endpoint") or (default[0] if len(default) == 1 else "")
    require(isinstance(ep, str) and ep in eps and grant.has("endpoints", ep), "endpoint_denied")
    policy = change.get("policy", "round_robin")
    require(policy in ("round_robin", "least_conn", "weighted"), "unsupported_policy")
    prefix = path(change.get("path", "/"))
    require(not raw or prefix == "/", "unsupported_path")
    rule = dict(route=rid, domain=host, edges=targets, endpoint=ep, protocol=proto, port=port,
                policy=policy, path=prefix, deployment=key, environment=dep["environment"],
                application=dep["project"])
    if policy == "weighted":
        weights = change.get("weights")
        require(type(weights) is dict and weights and all(type(n) is int and 0 < n <= 100
                for n in weights.values()), "invalid_weights")
        rule["weights"] = weights
    else:
        require("weights" not in change, "invalid_weights")
    if proto == "https":
        cert = label(change.get("cert"))
        names = conf.get("certificates", {}).get(cert, [])
        require(any(matches(n, host) if host else all(
            net["edges"][e]["address"] == n for e in targets) for n in names), "certificate_mismatch")
        rule["cert"] = cert
    else:
        require("cert" not in change, "invalid_certificate")
    units.backends(site, dep, release, rule, db.get("drain", key, False) or {})
    return rule


def plan_entry(db, site, grant, dep, release, args, bound, effect):
    """Resolve launch-time domains against the same registry as route_set.

    With multiple ports/protocols the operator must set an explicit default
    listener. Never guess which port to publish on or reuse an arbitrary edge.
    """
    if not args.get("ingress"):
        return args
    net = desired(db)
    conf = site["edge_control"]
    others, created = [], []
    for request in args["ingress"]:
        require(type(request) is dict and "domain" in request, "invalid_domain")
        host = domain(request["domain"])
        if not any(host == z or host.endswith("." + z) for z in net["zones"]):
            require(site.get("network", {}).get("zones"), "zone_missing")
            others.append(request)
            continue
        fields(request, "domain", "path endpoint")
        prefix = path(request.get("path", "/"))
        match = next((r for r in net["routes"].values() if r["domain"] == host and
                      r["path"] == prefix and r["deployment"] == dep["deployment"]), None)
        if match:
            require(permits_route(grant, net, match), "route_denied")
            require(request.get("endpoint", match["endpoint"]) == match["endpoint"], "route_conflict")
            continue
        policy = conf.get("default_listener")
        if not policy:
            ports = conf.get("ports", [80, 443])
            require(len(ports) == 1 and ports[0] != 443, "listener_required")
            policy = dict(protocol="http", port=ports[0])
        fields(policy, "protocol port", "cert")
        require(policy["protocol"] in ("http", "https"), "listener_required")
        c = dict(request, **policy, path=prefix)
        rid = "r-" + digest([dep["deployment"], c])[:18]
        rule = _new_route(db, site, grant, net, c, dict(dep, state="running"), rid, release)
        net["routes"][rid] = rule
        created.append(rule)
    if created:
        reconcile_rules(db, site, grant, net)
        net["revision"] += 1
        bound["entry_change"] = net
        effect["entry_routes"] = created
        if additions := channels.added_lines(desired(db), net):
            effect["added_lines"] = additions
        effect.pop("no_change", None)
    other_args = {k: v for k, v in args.items() if k != "ingress"}
    if others:
        other_args["ingress"] = others
    return other_args


def commit_entry(db, op, bound):
    """Part of the same transaction as the verified release and its receipt."""
    net = bound.get("entry_change")
    if net is not None:
        previous = desired(db)
        require(previous["revision"] + 1 == net["revision"], "stale_plan")
        if additions := channels.added_lines(previous, net):
            op["added_lines"] = additions
        db.put("network", "desired", net)
        op.update(network_revision=net["revision"], ingress_status="pending_verification",
                  hint="已提交路由，需通过 inspect(view=network) 和入口请求核实外部访问。")
        op["steps"].append(dict(step="routes_registered", at=now(), revision=net["revision"]))


def validate_deployment(db, site, dep, release, action, args, lock):
    """Pin route assumptions into preview, including arrivals after preview."""
    if action not in ("publish", "deploy", "rollback", "change_runtime", "undeploy"):
        return
    key = dep["deployment"]
    rules = [r for r in desired(db)["routes"].values() if r["deployment"] == key]
    if not rules:
        return
    require(action != "undeploy", "remove_routes_first")
    if args.get("intent") == "stop":
        return
    candidate = dict(dep, replicas=args["replicas"]) if args.get("intent") == "scale" else dep
    disabled = db.get("drain", key, False) or {}
    for rule in rules:
        units.backends(site, candidate, release, rule, disabled)
    lock["routes"] = [rules, disabled]


def reconcile_rules(db, site, grant, net):
    claims = []
    for row in net["routes"].values():
        host = row["domain"]
        if host:
            edges = choose(net, host)[2]["edges"]
            if edges != row["edges"]:
                dep = db.get("deployment", row["deployment"])
                require(permits_route(grant, net, row), "route_denied")
                grant.approved("set_ingress", dep)
                for e in set(edges + row["edges"]):
                    check_edge(grant, e)
                row["edges"] = edges
        row["_old"] = row.get("links", {})
        row["links"] = {}
        raw = row["protocol"] in ("tcp", "udp")
        for edge in row["edges"]:
            require(row["port"] not in _occupied(net, edge), "port_conflict")
            line = row.get("_old", {}).get(edge)
            if not line or bool(net["lines"][line]["dedicated"]) != raw:
                line = bind(net, site, grant, edge, row["environment"], row["route"] if raw else "")
            row["links"][edge] = line
            for other in claims:
                if edge not in other["edges"] or row["port"] != other["port"]:
                    continue
                if (row["protocol"] == "udp") != (other["protocol"] == "udp"):
                    continue
                require(not raw and other["protocol"] not in ("tcp", "udp") and
                        host and other["domain"] and (row["protocol"] == "https") ==
                        (other["protocol"] == "https"), "port_conflict")
                if host == other["domain"]:
                    require(row.get("cert") == other.get("cert"), "shared_host_policy_conflict")
                    require(row["path"] != other["path"], "route_conflict")
        row.pop("_old")
        claims.append(row)
    net["lines"] = {k: line for k, line in net["lines"].items()
                    if not line["dedicated"] or any(k in r["links"].values() for r in claims)}


def change(db, site, grant, net, kind, c, dep):
    conf = site["edge_control"]
    require(type(c) is dict, "invalid_fields")
    if kind.startswith("route_"):
        key = label(c["route"]) if "route" in c else "r-" + digest([dep["deployment"], c])[:18]
        if "route" in c or key in net["routes"]:
            current = net["routes"].get(key)
            require(current and current["deployment"] == dep["deployment"] and
                    permits_route(grant, net, current), "route_missing")
        if kind == "route_remove":
            fields(c, "route")
            del net["routes"][key]
        else:
            net["routes"][key] = _new_route(db, site, grant, net, c, dep, key)
    elif kind.startswith(("zone_", "record_")):
        z = domain(c["zone"])
        require(not z.startswith("*") and grant.has("zones", z), "zone_denied")
        if kind == "zone_add":
            fields(c, "zone", "edges wildcard provider")
            require(z not in net["zones"] and not any(r["name"] == z for r in
                    site.get("network", {}).get("zones", [])), "zone_exists")
            provider = c.get("provider", "external")
            require(provider in ("external", "managed"), "invalid_provider")
            require(provider == "external" or conf.get("dns", {}).get(z, {}).get("kind") == "cloudflare",
                    "dns_provider_required")
            net["zones"][z] = dict(zone=z, provider=provider, records={})
            require(type(c.get("wildcard", False)) is bool, "invalid_fields")
            if c.get("edges"):
                _set_record(net, z, "@", c["edges"], grant)
            if c.get("wildcard"):
                _set_record(net, z, "*", c.get("edges"), grant)
        else:
            if kind in ("zone_remove", "record_remove"):
                row = net["zones"].get(z)
                require(row, "zone_missing")
                if kind == "zone_remove":
                    require(not row["records"], "zone_in_use")
                    del net["zones"][z]
                else:
                    require(row["provider"] == "external", "managed_record")
                    name = c["name"]
                    require(isinstance(name, str) and name in row["records"], "dns_record_missing")
                    for e in row["records"][name]["edges"]:
                        check_edge(grant, e)
                    require(not any(r["domain"] and choose(net, r["domain"])[:2] == (z, name)
                                    for r in net["routes"].values()), "record_in_use")
                    del row["records"][name]
                return net
            fields(c, "zone name edges")
            require(z in net["zones"], "zone_missing")
            _set_record(net, z, c["name"], c["edges"], grant)
    else:
        key = label(c["edge"])
        check_edge(grant, key)
        if kind in ("edge_reset", "edge_remove", "line_unbind"):
            require(key in net["edges"], "unknown_edge")
            links = [v for v in net["lines"].values() if v["edge"] == key]
            if kind == "edge_reset":
                grant.approved("edge_installer", {})
                require(db.get("edge_identity", key, False), "not_enrolled")
                for line in links:
                    require(grant.has("environments", line["environment"]), "line_denied")
                for r in net["routes"].values():
                    if key in r["edges"]:
                        require(permits_route(grant, net, r), "route_denied")
                        grant.approved("set_ingress", dict(r, project=r["application"]))
                net["edges"][key]["generation"] = net["revision"] + 1
            elif kind == "line_unbind":
                env = label(c["environment"])
                require(grant.has("environments", env), "line_denied")
                require(not any(r["environment"] == env and key in r["edges"]
                                for r in net["routes"].values()), "line_in_use")
                for v in links:
                    if v["environment"] == env:
                        del net["lines"][v["id"]]
            else:
                require(not links and not db.get("edge_identity", key, False)
                        and not any(key in r["edges"] for zone in net["zones"].values()
                                    for r in zone["records"].values()), "edge_in_use")
                del net["edges"][key]
            return net
        if kind == "edge_add":
            fields(c, "edge address", "environment control_port transport")
            require("transport" not in c or c.get("environment"), "transport_requires_environment")
            try:
                addr = ipaddress.IPv4Address(c["address"])
            except ValueError:
                raise Refusal("invalid_address") from None
            require(not conf.get("loopback_only") or str(addr) == "127.0.0.1", "address_denied")
            require(addr.is_global or (addr.is_loopback and conf.get("allow_loopback"))
                    or str(addr) in conf.get("allowed_addresses", []), "address_denied")
            require(not addr.is_multicast and not addr.is_unspecified, "address_denied")
            require(key not in net["edges"] and key not in site.get("network", {}).get("edges", {})
                    and all(e["address"] != str(addr) for e in net["edges"].values()), "edge_exists")
            port = channels.control_port(conf, c.get("control_port", conf.get("control_port", 7000)))
            _client_url(conf)
            net["edges"][key] = dict(edge=key, address=str(addr), control_port=port,
                                     generation=net["revision"]+1)
        else:
            fields(c, "edge environment", "transport control_port")
        if "environment" in c:
            def authorize(rule):
                require(permits_route(grant, net, rule), "route_denied")
                grant.approved("set_ingress", db.get("deployment", rule["deployment"]))
            bind(net, site, grant, key, c["environment"], changes=c, authorize_route=authorize)
    reconcile_rules(db, site, grant, net)
    return net


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def installer(db, site, actor, args):
    fields(args, "edge")
    grant = Grant(site, actor)
    edge = label(args["edge"])
    grant.approved("manage_network", {})
    check_edge(grant, edge)
    grant.approved("edge_installer", {})
    if edge in site.get("edge_adoption", {}):
        return edge_adopt.issue(db, site, actor, edge, _client_url(site["edge_adoption"][edge]))
    require(site.get("edge_control"), "network_unavailable")
    url = _client_url(site["edge_control"])
    with db.atomic():
        entry = desired(db)["edges"].get(edge)
        require(entry, "not_found")
        require(not db.get("edge_identity", edge, False), "already_enrolled")
        enroll = secrets.token_urlsafe(32)
        expires = now() + 600000
        db.put("edge_invite", edge, dict(proof=_sha(enroll), actor=actor, expires_at=expires))
    script = url + "/edge/runtime.py"
    # The downloaded file knows only a public URL. A short-lived enrollment is
    # supplied separately so reverse proxy request logs never contain a secret.
    state = ".loom-edge-" + edge + "-" + str(entry["generation"])
    sha = hashlib.sha256(runtime_source()).hexdigest()
    command = (f'python -c "import urllib.request as u,hashlib,pathlib,subprocess,sys;'
               f'b=u.urlopen(\'{script}\',timeout=20).read();'
               f'hashlib.sha256(b).hexdigest()==\'{sha}\' or sys.exit(1);'
               f'p=pathlib.Path(\'{state}\');p.mkdir(mode=448,exist_ok=True);'
               f'f=p/\'edge_runtime.py\';f.write_bytes(b);'
               f'subprocess.check_call([sys.executable,str(f),\'--manager\',\'{url}\','
               f'\'--edge\',\'{edge}\',\'--enroll\',\'{enroll}\',\'--state\',str(p),\'--install\'])"')
    return dict(command=command, install_script=command[len('python -c "'):-1]+"\n", script_url=script, install_url=script, expires_at=expires,
                enroll=enroll, sha256=sha)


def runtime_source():
    return (Path(__file__).resolve().parents[1] / "providers" / "edge_runtime.py").read_bytes()


def callback(db, headers, kind, data):
    if kind == "enroll" and isinstance(data, dict) and data.get("mode") == "existing":
        return edge_adopt.callback(db, headers, data)
    bearer = headers.get("Authorization", "")
    require(bearer.startswith("Bearer ") and len(bearer) > 26, "denied")
    proof = _sha(bearer[7:])
    fields(data, "edge identity", "platform version revision status lines routes logs error listeners public_keys")
    key = label(data["edge"])
    ident = data["identity"]
    require(isinstance(ident, str) and 1 <= len(ident) <= 160, "invalid_identity")
    with db.atomic():
        site = db.site()
        require(site.get("edge_control") and key in desired(db)["edges"], "denied")
        record = db.get("edge_identity", key, False)
        if kind == "enroll":
            inv = db.get("edge_invite", key, False)
            require(not record and inv and inv.get("expires_at", 0) > now()
                    and hmac.compare_digest(inv["proof"], proof), "denied")
            owner = Grant(site, inv["actor"])
            owner.approved("manage_network", {})
            owner.approved("edge_installer", {})
            check_edge(owner, key)
            token = secrets.token_urlsafe(40)
            db.put("edge_identity", key, dict(identity=ident, proof=_sha(token), since=now(),
                                             seed=secrets.token_hex(32)))
            db.put("edge_invite", key, {})
            return dict(token=token)
        require(record and hmac.compare_digest(record["proof"], proof)
                and record["identity"] == ident, "denied")
        config = make_config(db, site, only=key)
        unsupported = data.get("version") != "3.0" and any(
            l["transport"] != "frp_tcp" for l in config["lines"])
        if unsupported:
            # A legacy client treats unknown lines as FRP, including WG's UDP port.
            report(db, key, dict(status="pending", error="edge_runtime_upgrade"), config)
        else:
            report(db, key, data, config)
    require(not unsupported, "edge_runtime_upgrade")
    return config


def make_config(db, site, only=None):
    """Pin every edge to its own lines. Upstream addresses stay at the origin."""
    net = desired(db)
    tokens = db.all("edge_identity")
    observations = db.all("edge_report")
    conf = site["edge_control"]
    bind_addr = conf.get("bind", "127.0.0.1" if conf.get("allow_loopback") else "0.0.0.0")
    lines, routes = [], []
    for key, line in sorted(net["lines"].items()):
        edge = line["edge"]
        if (only and only != edge) or edge not in tokens:
            continue
        remote = net["edges"][edge]
        secret = hmac.digest(bytes.fromhex(tokens[edge]["seed"]), key.encode(), "sha256").hex()
        mode = channels.method(line)
        item = dict(id=key, server=remote["address"], control_port=line["control_port"],
                    bind=bind_addr, token=secret, local_port=line["local_port"],
                    remote_port=line["remote_port"], transport=mode)
        if mode == "wireguard":
            peer = line["peer_id"]
            partner = observations.get("@origin" if only else edge, {})
            item.update(peer_id=peer, edge_ip=line["edge_ip"], origin_ip=line["origin_ip"],
                        peer_public_key=partner.get("public_keys", {}).get(peer, ""))
        elif mode == "direct":
            item["origin_address"] = line["origin_address"]
        lines.append(item)
        for r in net["routes"].values():
            if r["links"].get(edge) != key:
                continue
            dep = db.get("deployment", r["deployment"], False)
            if not dep or dep["state"] != "running":
                continue
            rel = db.get("release", dep["release_id"])
            body = dict(id=r["route"] + "." + key, line=key, protocol=r["protocol"],
                        bind=bind_addr, port=r["port"], path=r["path"], host=r["domain"],
                        policy=r["policy"])
            if r.get("cert"):
                body["cert"] = r["cert"]
            if not only:
                body["backends"] = units.backends(site, dep, rel, r,
                                                  db.get("drain", r["deployment"], False) or {})
            routes.append(body)
    rev = digest([lines, routes])[:24]
    return dict(revision=rev, lines=lines, routes=routes, network_revision=net["revision"])


def report(db, edge, row, config):
    """Persist small observations only. Do not copy caller-provided diagnostic text."""
    valid = {r["id"] for r in config["routes"]}
    keys = {r["id"] for r in config["lines"]}
    def number(v):
        return v if type(v) in (int, float) and 0 <= v <= 10**15 else 0
    def stat(r):
        return "ready" if r.get("status") == "ready" else "pending"
    prev = db.get("edge_report", edge, False) or {}
    def records(name, permitted):
        rows = row.get(name, [])
        require(isinstance(rows, list), "invalid_report")
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
                and r["id"] in permitted]
    entries = records("lines", keys)
    lines = {r["id"]: stat(r) for r in entries}
    peers = {l["peer_id"] for l in config["lines"] if l.get("transport") == "wireguard"}
    public_keys = {k: v for k, v in prev.get("public_keys", {}).items() if k in peers}
    # A key can change independently of the desired network (restart or failover).
    # Remember which peer the reported probe was actually configured to reach.
    partners = {l["peer_id"]: l["peer_public_key"] for l in config["lines"] if l.get("peer_id")}
    if row.get("revision") == config["revision"]:
        updates = row.get("public_keys", {})
        require(isinstance(updates, dict) and all(
            k in peers and channels.valid_public_key(v) for k, v in updates.items()), "invalid_peer_key")
        public_keys.update(updates)
    def diagnostic(r):
        value = r.get("error")
        return value if isinstance(value, str) and value in channels.HINTS else ""
    errors = {r["id"]: diagnostic(r) for r in entries if diagnostic(r)}
    status = {r["id"]: dict(status=stat(r), **{k: number(r.get(k)) for k in ("requests", "errors", "active")})
              for r in records("routes", valid)}
    logs = {r["seq"]: r for r in prev.get("logs", []) if r["id"] in valid}
    for item in records("logs", valid)[-160:]:
        seq = digest(item)[:24]
        code = item.get("status")
        logs[seq] = dict(seq=seq, id=item["id"], at=number(item.get("at")), ms=number(item.get("ms")),
                         status=code if code in ("ok", "error") or type(code) is int else "unknown",
                         backend=str(item.get("backend", ""))[:80])
    db.put("edge_report", edge, dict(observed=now(), revision=str(row.get("revision", ""))[:64],
           current=config["revision"], network_revision=config.get("network_revision"),
           public_keys=public_keys, partners=partners, errors=errors, error=diagnostic(row),
           status=stat(row), lines=lines, routes=status,
           logs=list(logs.values())[-250:]))


def _resolve(conf, name):
    if conf.get("dns_resolver"):
        import dns.resolver
        address, port = conf["dns_resolver"].rsplit(":", 1)
        client = dns.resolver.Resolver(configure=False)
        client.nameservers = [str(ipaddress.ip_address(address))]
        client.port = int(port)
        try:
            return sorted({str(r) for r in client.resolve(name + ".", "A", lifetime=2)})
        except dns.exception.DNSException:
            return []
    try:
        return sorted({v[4][0] for v in socket.getaddrinfo(name, 0, socket.AF_INET)})
    except OSError:
        return []


def observe_dns(db, site):
    """Never hold the site writer transaction during provider calls."""
    from providers import network
    conf = site["edge_control"]
    net = desired(db)
    for zone in net["zones"].values():
        for rule in zone["records"].values():
            key = zone["zone"]
            name = fqdn(key, rule["name"])
            expected = [net["edges"][e] for e in rule["edges"]]
            stamp = digest([zone["provider"], name, expected])
            old = db.get("edge_dns", name, False) or {}
            try:
                if zone["provider"] == "managed":
                    provider = conf["dns"][key]
                    step = network._managed_dns(provider, key, name, key, expected,
                                                "single", old.get("owned", False), [])
                    if step:
                        require(step["before"] == old.get("owned", []), "network_drift")
                        old["owned"] = network._dns_write(provider, step, step["before"], step["desired"])
                result = _resolve(conf, name.replace("*.", "loom-wildcard-check."))
                status = "verified" if result == sorted(e["address"] for e in expected) else "pending_dns"
            except (OSError, ValueError, KeyError, ImportError, Refusal):
                status, result = "provider_error", []
            db.put("edge_dns", name, dict(observed=now(), stamp=stamp, status=status,
                                          owned=old.get("owned", []), addresses=result))



    # Checking the wildcard alone cannot detect an exact record maintained
    # outside the site. Observe every concrete route without writing that name.
    for host in {r["domain"] for r in net["routes"].values() if r["domain"]}:
        z, slot, record = choose(net, host)
        if "*" not in slot or host.startswith("*."):
            continue
        target = sorted(net["edges"][e]["address"] for e in record["edges"])
        try:
            result = _resolve(conf, host)
        except (OSError, ValueError, ImportError):
            result = []
        db.put("edge_route_dns", host, dict(stamp=digest([z, host, target]), observed=now(),
                                            addresses=result, verified=result == target))


def _fresh(status):
    return status and now() - status["observed"] < 15000 and status["current"] == status["revision"]


def inspect(db, site, grant, scope=None):
    grant.check("status", {})
    net = desired(db)
    reports, tokens, records = db.all("edge_report"), db.all("edge_identity"), db.all("edge_dns")
    hosts = db.all("edge_route_dns")
    connector = reports.get("@origin", {})
    edges, zones, lines, routes = [], [], [], []
    for key, row in net["edges"].items():
        if not grant.has("edges", key):
            continue
        obs = reports.get(key, {})
        state = "awaiting_install" if key not in tokens else (
            obs["status"] if _fresh(obs) else "syncing" if now()-obs.get("observed", 0)<15000 else "offline")
        edges.append(dict(row, identity=tokens.get(key, {}).get("identity"), status=state,
                          last_seen=obs.get("observed")))
    for name, row in net["zones"].items():
        if not grant.has("zones", name):
            continue
        visible = []
        for s, rule in row["records"].items():
            if not all(grant.has("edges", e) for e in rule["edges"]):
                continue
            fq = fqdn(name, s)
            ev = records.get(fq, {})
            expected = [net["edges"][e] for e in rule["edges"]]
            current = (ev.get("stamp") == digest([row["provider"], fq, expected])
                       and now()-ev.get("observed", 0)<120000)
            visible.append(dict(rule, status=ev["status"] if current else "pending_dns",
                                observed=ev.get("observed")))
        zones.append(dict(row, records=visible))
    for ident, line in net["lines"].items():
        if grant.has("edges", line["edge"]) and grant.has("environments", line["environment"]):
            obs = reports.get(line["edge"], {})
            both = (obs, connector)
            mode = channels.method(line)
            exchanged = True
            if mode == "wireguard":
                peer = line["peer_id"]
                exchanged = all(v.get("public_keys", {}).get(peer)
                                and v["public_keys"][peer] == other.get("partners", {}).get(peer)
                                for v, other in (both, both[::-1]))
            ok = exchanged and all(_fresh(v) and v.get("network_revision") == net["revision"]
                                   and v["lines"].get(ident) == "ready" for v in both)
            result = dict(line, transport=mode, status="ready" if ok else "pending")
            result.pop("origin_address", None)
            if not ok:
                faults = [(side, v.get("errors", {}).get(ident) or v.get("error"))
                          for side, v in (("公网节点", obs), ("环境网关", connector))
                          if v.get("network_revision") == net["revision"] and now()-v.get("observed", 0)<15000]
                faults = [p for p in faults if p[1] in channels.HINTS]
                if line["edge"] not in tokens:
                    side, reason = "", "awaiting_install"
                else:
                    side, reason = next((p for p in faults if p[1] not in
                        ("wireguard_peer_pending", "line_unreachable", "wireguard_unreachable")),
                        faults[0] if faults else ("", "syncing"))
                result.update(error=reason, hint=(side + " · " if side else "") + channels.HINTS[reason])
            lines.append(result)
    ok_lines = {r["id"] for r in lines if r["status"] == "ready"}
    for rule in net["routes"].values():
        if not permits_route(grant, net, rule):
            continue
        status = "ready"
        for e, line in rule["links"].items():
            ref = rule["route"] + "." + line
            if line not in ok_lines or any(v.get("routes", {}).get(ref, {}).get("status") != "ready"
                                           for v in (connector, reports.get(e, {}))):
                status = "pending_line" if line not in ok_lines else "pending_backend"
                break
        if rule["domain"]:
            zone, key, _ = choose(net, rule["domain"])
            if not grant.has("zones", zone):
                continue
            if status == "ready" and not any(r["status"] == "verified" and r["name"] == key
                    for z in zones if z["zone"] == zone for r in z["records"]):
                status = "pending_dns"
            host = rule["domain"]
            if "*" in key and not host.startswith("*.") and status == "ready":
                obs = hosts.get(host, {})
                target = sorted(net["edges"][e]["address"] for e in rule["edges"])
                if (obs.get("stamp") != digest([zone, host, target]) or not obs.get("verified")
                        or now()-obs.get("observed", 0) >= 120000):
                    status = "pending_dns"
        routes.append(dict(rule, status=status))
    # Existing independently provisioned sites remain visible with explicit ownership.
    network = site.get("network", {})
    external_routes, published = [], set()
    if network.get("zones"):
        from manager import routing
        for dep in db.all("deployment").values():
            if dep["state"] == "removed" or not dep.get("ingress") or not grant.sees(dep):
                continue
            for record in routing.paths(site, dep):
                host = record["domain"]
                if (not grant.has("endpoints", record["endpoint"])
                        or not all(grant.has("edges", e) for e in record["edges"])
                        or not (grant.has("domains", host) or any(matches(p, host)
                            for p in (grant.data or {}).get("domains", [])))):
                    continue
                external_routes.append(dict(route=record["ingress_id"], external=True,
                    deployment=dep["deployment"], application=dep["project"], environment=dep["environment"],
                    endpoint=record["endpoint"], domain=host, path=record["path"], edges=record["edges"],
                    lines=record["lines"], status=record["public_check"]))
                published.add(host)
    for name, edge in network.get("edges", {}).items():
        if grant.has("edges", name):
            edges.append(dict(edge=name, address=edge.get("address", ""), external=True,
                              status="external", control_port=None,
                              **edge_adopt.summary(db, site, name)))
            assignments = set(edge.get("tunnels", {}))
            assignments.update(r["environment"] for r in external_routes if name in r["edges"])
            for env in sorted(assignments):
                if grant.has("environments", env):
                    lines.append(dict(edge=name, environment=env, status="external", external=True,
                                      **edge_line(network, edge, env)))
    for zone in network.get("zones", []):
        suffix = zone["name"]
        if grant.has("zones", suffix) or any(h == suffix or h.endswith("."+suffix) for h in published):
            zones.append(dict(zone=suffix, provider="external", records=[], external=True))
    if scope:
        for k in ("application", "deployment", "environment"):
            if k in scope:
                label(scope[k])
                routes = [r for r in routes if r[k] == scope[k]]
                external_routes = [r for r in external_routes if r[k] == scope[k]]
        if scope.get("environment"):
            lines = [l for l in lines if l["environment"] == scope["environment"]]
        if scope.get("deployment") or scope.get("application"):
            used = {key for r in routes for key in r["links"].values()}
            used_external = {(r["environment"], e) for r in external_routes for e in r["edges"]}
            lines = [l for l in lines if l.get("id") in used or
                     (l.get("external") and (l["environment"], l["edge"]) in used_external)]
        if any(k in scope for k in ("environment", "deployment", "application")):
            targets = {l["edge"] for l in lines}
            edges = [e for e in edges if e["edge"] in targets]
            zones = [dict(z, records=[r for r in z["records"] if targets.intersection(r["edges"])])
                     for z in zones if any(targets.intersection(r["edges"]) for r in z["records"]) or
                     (z.get("external") and any(r["domain"] == z["zone"] or
                       r["domain"].endswith("."+z["zone"]) for r in external_routes))]
        if "query" in scope:
            q = scope["query"]
            require(type(q) is str and len(q) <= 256)
            def matching(rows):
                return [row for row in rows if q.casefold() in str(row).casefold()]
            edges, zones, lines, routes = map(matching, (edges, zones, lines, routes))
            external_routes = matching(external_routes)
    return dict(edges=edges, zones=zones, lines=lines, routes=routes, external_routes=external_routes,
                **transport_options(site, grant),
                can_issue_installer=allowed(grant, "edge_installer") and allowed(grant, "manage_network"),
                revision=net["revision"], listener_ports=site.get("edge_control", {}).get("ports", [80, 443]))


def traffic(db, site, grant, args):
    fields(args, "view route", "limit since")
    grant.check("diagnose", {})
    require(grant.has("audit", "logs"), "denied")
    n = args.get("limit", 40)
    since = args.get("since", "0")
    require(type(n) is int and 0 < n <= 100 and isinstance(since, str) and
            re.fullmatch(r"[0-9]{1,16}", since))
    row = next((r for r in inspect(db, site, grant)["routes"] if r["route"] == args["route"]), None)
    require(row, "not_found")
    logs, connections = [], []
    for edge, key in row["links"].items():
        obs = db.get("edge_report", edge, False)
        if _fresh(obs):
            rid = row["route"]+"."+key
            if rid in obs["routes"]:
                connections.append(dict(obs["routes"][rid], edge=edge, at=obs["observed"]))
            logs.extend(dict(l, edge=edge) for l in obs["logs"]
                        if l["id"] == rid and l["at"] >= int(since))
    return dict(logs=sorted(logs, key=lambda l: l["at"], reverse=True)[:n],
                connections=connections, status=row["status"] if connections else "not_observed")


_TRANSIENT = (psycopg.Error, Refusal, ValueError, KeyError, TypeError, RuntimeError, OSError)


def _acquire(db, role):
    # One acquisition per connection. Session advisory locks are reference counted.
    return db.db.execute("SELECT pg_try_advisory_lock(%s::bigint)",
                         db._lock_key(role)).fetchone()[0]


def _dns_loop(server, done, active):
    """DNS provider timeouts must never delay a replica or listener change."""
    while not done.is_set():
        try:
            if not active():
                done.wait(1)
                continue
            with closing(server.reopen()) as db:
                if not _acquire(db, "edge_dns"):
                    done.wait(1)
                    continue
                until, seen = 0, None
                while not done.is_set() and active():
                    rev = desired(db)["revision"]
                    if rev != seen or time.monotonic() >= until:
                        observe_dns(db, db.site())
                        seen, until = rev, time.monotonic() + 25
                    done.wait(1)
        except _TRANSIENT:
            print("DevOps DNS observer unavailable, retrying", flush=True)
            done.wait(2)


def _gateway_loop(server, done, active):
    from providers.edge_runtime import Connector

    db, connector = None, None
    try:
        while not done.is_set():
            try:
                if not active():
                    # Stop the old generation before relinquishing its live lock.
                    if connector:
                        connector.close()
                        connector = None
                    if db:
                        db.close()
                        db = None
                    done.wait(1)
                    continue
                if db is None:
                    db = server.reopen()
                    try:
                        owner = _acquire(db, "return_gateway")
                    except Exception:
                        db.close()
                        db = None
                        raise
                    if not owner:
                        db.close()
                        db = None
                        if connector:
                            connector.close()
                            connector = None
                        done.wait(1)
                        continue
                # Read a consistent snapshot without the site writer lock. Never
                # retain the transaction across package downloads or probes.
                with db.db.transaction():
                    db.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    site = db.site()
                    conf = site["edge_control"]
                    cfg = make_config(db, site)
                if cfg["lines"] or connector or (db.path / "return_gateway" / "wireguard").is_dir():
                    if not connector:
                        connector = Connector(db.path / "return_gateway", frp_dir=conf.get("frp_dir"))
                    data = connector.apply(cfg)
                    with db.atomic():
                        report(db, "@origin", data, cfg)
                done.wait(1)
            except _TRANSIENT:
                # A failed read or lost PG session freezes the last working
                # data plane. No new changes until this manager owns the lock
                # again. If a peer won on reconnect the branch above drains us.
                if db is not None and db.db.closed:
                    db.close()
                    db = None
                print("DevOps return gateway unavailable, retrying", flush=True)
                done.wait(1)
    finally:
        try:
            if connector:
                connector.close()
        finally:
            if db:
                db.close()


def run(server, done, active):
    """Operate the origin gateway and DNS provider under separate site locks."""
    import threading
    dns_done = threading.Event()
    dns = threading.Thread(target=_dns_loop, args=(server, dns_done, active),
                           name="edge-dns-observer", daemon=True)
    dns.start()
    try:
        _gateway_loop(server, done, active)
    finally:
        dns_done.set()
        dns.join()
