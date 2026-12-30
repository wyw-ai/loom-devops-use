"""Deployments own membership. No host addresses or commands from callers."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from manager import ingress
from manager.state import Grant
from sdk.contract import fields, label, require


def slot_for(site, dep):
    env = site["environments"].get(dep["environment"], {})
    slot = env.get("slots", {}).get(dep["name"])
    require(slot and slot.get("project") == dep["project"], "unbound_deployment")
    return slot


def members(site, dep, release):
    env = site["environments"][dep["environment"]]
    slot = slot_for(site, dep)
    spec = release.get("spec", {})
    for unit in spec.get("sequence", list(slot.get("units", {}))):
        if unit in dep.get("handed_off", ()):
            continue
        conf = slot.get("units", {}).get(unit, {})
        if "compose" in spec:
            conf = next((s for s in spec["compose"]["steps"] if s["service"] == unit), {})
        if dep["deployment"] == site.get("self_deployment_ref") and os.getenv("LOOM_CLUSTER_NODES"):
            from manager.fabric import nodes
            for node in nodes():
                yield dict(replica=node, unit=unit, host=node, member=node, config=conf, item={})
            continue
        base = conf.get("members") or [dict(name=unit)]
        count = dep.get("replicas", len(base) if conf.get("provider") == "docker" else 1)
        if not conf.get("members") and count > 1:
            base = [dict(name=str(i + 1)) for i in range(count)]
        for row in base[:count]:
            name = row["name"]
            ident = f"{unit}.{name}" if len(slot.get("units", {})) > 1 and name != unit else name
            yield dict(replica=ident, unit=unit, host=row.get("host") or conf.get("host")
                       or slot.get("host") or env.get("host") or env.get("executor") or "local",
                       member=name, config=conf, item=row)


def cluster_snapshot(db, site, dep):
    """Count verified pairs, not configured slots. Never probe a host on a read."""
    if not (site.get("self_deployment_ref") == dep.get("deployment")
            and dep.get("deployment") and os.getenv("LOOM_CLUSTER_NODES")):
        return None
    from manager import fabric
    # A native site may be inspected before its control tables are initialized.
    # Keep reads side-effect free and avoid aborting the caller's transaction.
    initialized = db.db.execute("""
        SELECT to_regclass('loom_devops.members') IS NOT NULL
           AND to_regclass('loom_devops.executor_members') IS NOT NULL
           AND to_regclass('loom_devops.coordinator') IS NOT NULL
    """).fetchone()[0]
    pairs = fabric.members(db) if initialized else [dict(node=n) for n in fabric.nodes()]
    versions = set()
    running = switching = 0
    for pair in pairs:
        manager, executor = pair.get("manager", {}), pair.get("executor", {})
        if dep["state"] != "running":
            pair["status"] = dep["state"]
        elif not (manager.get("ready") and executor.get("ready")):
            pair["status"] = "unavailable"
        else:
            versions.update((manager["artifact"], executor["artifact"]))
            if manager["artifact"] != executor["artifact"]:
                pair["status"] = "switching"
                switching += 1
            else:
                pair["status"] = "running"
                running += 1
    return pairs, dict(replicas=len(pairs), running_replicas=running,
                       switching_replicas=switching, mixed_versions=len(versions) > 1)


def remote_index(db, *, hosts=None, placements=None):
    """Read one snapshot per listing. Do not expose host credentials or ports."""
    from manager import fleet
    if placements is None:
        placements = fleet.instances(db)
    if not placements:
        return {}
    if hosts is None:
        hosts = fleet.active(db)
    index = {}
    for instance in placements:
        host = hosts.get(instance["host"])
        available = host and instance["environment"] in host["environments"] and fleet.online(host)
        status = "running" if instance["status"] == "healthy" else "unhealthy"
        row = dict(replica=instance["replica"], host=instance["host"], release_id=instance["release_id"],
                   status=status if available else "unavailable", actions=[])
        index.setdefault(instance["deployment"], []).append(row)
    return index


def remote_members(index, dep):
    if not index:
        return []
    return [row if row["release_id"] == dep["release_id"] else dict(row, status="drift")
            for row in index.get(dep["deployment"], ())]


def include_remote(dep, result, rows):
    """Project a total only on reads. Local replica settings still drive local operations."""
    if not rows:
        return
    running = result.get("running_replicas")
    base = dep.get("replicas", running)
    ready = sum(row["status"] == "running" for row in rows)
    result.update(base_replicas=base, remote_replicas=len(rows), running_remote_replicas=ready,
                  replicas=base + len(rows) if isinstance(base, int) else None,
                  running_replicas=running + ready if running is not None else None,
                  max_replicas=None)


def inventory(db, site, grant, key):
    dep = db.get("deployment", label(key))
    grant.check("status", dep)
    require(dep["state"] != "removed", "not_found")
    release = db.get("release", dep["release_id"])
    disabled = db.get("drain", key, False) or {}
    exists = site.get("edge_control") and any(
        r["deployment"] == key for r in (db.get("network", "desired", False) or {}).get("routes", {}).values())
    items = []
    replicas = list(members(site, dep, release))
    for row in replicas:
        conf, member = row.pop("config"), row.pop("item")
        row.pop("member")
        drained = disabled.get(row["replica"])
        actions = []
        if exists and grant.has("actions", "set_ingress") and dep["state"] == "running":
            actions.append("resume" if drained else "drain")
        if grant.has("audit", "logs") and member.get("log_file"):
            actions.append("logs")
        if grant.has("actions", "replica_terminal") and member.get("terminal_url"):
            actions.append("terminal")
        if grant.has("actions", "change_runtime") and grant.has("intents", "restart") and (
                len(replicas) == 1 and key != site.get("self_deployment_ref")):
            actions.append("restart")
        if dep.get("handed_off"):
            actions = []
        items.append(dict(row, status="drained" if drained else dep["state"],
                          health=dep.get("health", "unknown"), actions=actions))
    from manager.rollout import profile
    slot = slot_for(site, dep)
    result = dict(deployment=key, items=items, max_replicas=slot.get("max_replicas"))
    from manager.adoption import describe
    if review := describe(db, site, grant, dep):
        result["consistency"] = review
        by_name = {u["name"]: u for u in review.get("units", [])}
        for item in items:
            if review["blockers"]:
                item["actions"] = [a for a in item["actions"] if a == "logs"]
            if review["state"] == "probe_only":
                continue
            evidence = by_name.get(item["unit"])
            if not evidence or review["state"] == "unknown":
                item["health"] = "unknown"
            elif evidence["state"] != "match" and "observed_container" in review["blockers"]:
                item["health"] = ("unhealthy" if evidence["state"] == "absent"
                                  or evidence.get("reason") == "not_ready" else "unknown")
            elif evidence["state"] != "match":
                item["health"] = "unknown" if evidence["ready"] else "unhealthy"
    if snapshot := cluster_snapshot(db, site, dep):
        pairs, counts = snapshot
        result.update(runtime="cluster", cluster=pairs, **counts)
        statuses = {pair["node"]: pair["status"] for pair in pairs}
        for item in items:
            status = statuses[item["replica"]]
            if status == "unavailable":
                item.update(status="unavailable", health="unhealthy")
            elif status == "switching":
                item.update(status="switching", health="unknown")
    elif config := profile(slot):
        result.update(config, rolling=dep.get("rolling", config["defaults"]))
    # Route weights, drain, logs and terminal all use local slot membership.
    # Keep executor receipts separate so none can be targeted by those actions.
    remote = remote_members(remote_index(db), dep)
    if key in site.get("host_management", {}).get("deployments", {}) and not remote:
        result.update(replicas=len(items), running_replicas=sum(i["status"] == "running" for i in items))
    if remote:
        result["remote_instances"] = remote
        if not review or review["state"] == "verified":
            result["running_replicas"] = len(items) if dep["state"] == "running" else 0
        include_remote(dep, result, remote)
    return result


def details(db, actor, args, terminal=False):
    fields(args, "deployment replica", "" if terminal else "view limit")
    site = db.site()
    grant = Grant(site, actor)
    dep = db.get("deployment", label(args["deployment"]))
    grant.check("replica_terminal" if terminal else "diagnose", dep)
    rows = inventory(db, site, grant, dep["deployment"])["items"]
    require(any(v["replica"] == args["replica"] and ("terminal" if terminal else "logs") in v["actions"]
                for v in rows), "denied")
    item = next(v["item"] for v in members(site, dep, db.get("release", dep["release_id"]))
                if v["replica"] == args["replica"])
    if terminal:
        # The user authenticates at the site-configured gateway. Only allow static links.
        url = item["terminal_url"]
        parts = urlsplit(url)
        require(parts.scheme == "https" and parts.hostname and not any(
            (parts.username, parts.password, parts.query, parts.fragment)), "invalid_terminal")
        with db.atomic():
            from manager.state import now
            from sdk.contract import new
            db.put("terminal_access", new("access"), dict(actor=actor, at=now(), **args))
        return dict(url=url)
    n = args.get("limit", 50)
    require(type(n) is int and 1 <= n <= 100)
    path = Path(item["log_file"])
    require(path.is_absolute() and path.is_file() and not path.is_symlink(), "logs_unavailable")
    with path.open("rb") as f:
        f.seek(max(0, f.seek(0, 2) - 16384))
        import re
        text = re.sub(r"(?i)(authorization|cookie|password|token|api[_-]?key)\s*[:=].*",
                      r"\1 [redacted]", f.read(16384).decode("utf8", "replace"))
        return dict(logs=text.splitlines()[-n:])


def endpoints(site, dep, release):
    names = site.get("edge_control", {}).get("allow_endpoints", [])
    policy = site["environments"][dep["environment"]].get("ingress", {}).get(
        "projects", {}).get(dep["project"], {})
    allowed = policy.get("endpoints", names)
    return {name: val for name, val in ingress.release_endpoints(site, dep, release).items()
            if name in allowed or "*" in allowed}


def backends(site, dep, release, route, drained):
    """Use only the operator's placement, not even a port from the application repo."""
    ep = endpoints(site, dep, release).get(route["endpoint"])
    require(ep, "endpoint_unavailable")
    proto = route["protocol"]
    require((proto in ("http", "https", "websocket") and ep["protocol"] in ("http", "https", "websocket"))
            or (proto in ("tcp", "udp") and ep["protocol"] == proto), "endpoint_protocol_mismatch")
    out = []
    eligible = set()
    for row in members(site, dep, release):
        if row["unit"] != ep["unit"]:
            continue
        eligible.add(row["replica"])
        if drained.get(row["replica"]):
            continue
        conf, member = row["config"], row["item"]
        host = member.get("backend_host", "127.0.0.1")
        port = member.get("port", conf.get("port"))
        if conf.get("internal") and conf.get("provider") == "docker":
            from providers.replicas import backends as pool
            host, port = pool(site, dep, ep["unit"], conf, ep)[row["member"]].rsplit(":", 1)
            port = int(port)
        require(type(port) is int and 0 < port <= 65535, "missing_backend_port")
        backend = dict(id=row["replica"], host=host, port=port, protocol=ep["protocol"],
                       weight=route.get("weights", {}).get(row["replica"], 1))
        if ep.get("health"):
            backend["health"] = ep["health"]
        if ep.get("tls_name"):
            backend["server_name"] = ep["tls_name"]
        out.append(backend)
    require(out, "no_active_backends")
    if route["policy"] == "weighted":
        require(set(route["weights"]) == eligible, "review_traffic_weights")
    return out
