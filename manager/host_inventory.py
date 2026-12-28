"""Project runtime placements and explicit registrations without changing authority."""
from collections import defaultdict
from operator import itemgetter
import re

from manager import machine, units
from sdk.contract import Refusal, digest


def _base(key, name, platform=""):
    return dict(host=key, name=name, platform=platform, source="runtime", managed=False,
                runtime=True, maintenance=False, environments=[], managed_environments=[],
                executor="", executors=[], oi_host="", capabilities=[], resources={}, last_seen=0,
                online=False, status="unknown", in_use=False, instances=[])


def _runtime(db, site, grant):
    """A pool is one placement only when all members identify the same machine."""
    nodes = machine.executors(db)
    standalone = not nodes
    if standalone:
        nodes = {"local": machine.local()}
    groups = defaultdict(list)
    for node, info in sorted(nodes.items()):
        groups[info.get("machine") or "node:" + node].append(node)
    rows, locations, bindings = {}, {}, defaultdict(set)
    environments = {k: v for k, v in site.get("environments", {}).items()
                    if grant.has("environments", k)}

    def pool(env):
        if not env.get("slots") and env.get("modes") == [] and not (env.get("executor") or env.get("executors")):
            return []
        return env.get("executors") or [env.get("executor") or ("local" if standalone else "")]

    visible_nodes = {n for env in environments.values() for n in pool(env)}
    if grant.has("environments", "*"):
        visible_nodes.update(nodes)
    for group, members in groups.items():
        selected = [n for n in members if n in visible_nodes]
        if not selected:
            continue
        first = selected[0]
        key = "runtime-" + first
        name = "本机" if standalone else "运行主机 · " + " / ".join(selected)
        row = rows[group] = _base(key, name, nodes[first].get("platform", ""))
        row.update(executors=selected, executor=first, online=any(nodes[n]["online"] for n in selected),
                   last_seen=max(nodes[n]["last_seen"] for n in selected))
        if row["online"]:
            row["status"] = "online"
        elif row["last_seen"]:
            row["status"] = "offline"
        for n in selected:
            locations[n] = group

    for name, env in environments.items():
        for group in {locations[n] for n in pool(env) if n in locations}:
            rows[group]["environments"].append(name)
    # Only operator-confirmed aliases within the configured OIS instance.
    cfg = site.get("host_management", {})
    aliases = cfg.get("executor_hosts", {})
    for node, record in (aliases.items() if isinstance(aliases, dict) else ()):
        group = locations.get(node)
        if not group or not isinstance(record, dict):
            continue
        if isinstance(record.get("name"), str) and record["name"].strip():
            rows[group]["name"] = record["name"].strip()[:80]
        ids = record.get("oi_hosts")
        if isinstance(ids, list) and record.get("instance_id", cfg.get("instance_id")) == cfg.get("instance_id"):
            for oid in ids:
                if isinstance(oid, str) and oid:
                    bindings[oid, None].add(group)

    unresolved = []
    if not grant.has("actions", "status"):
        return rows, bindings, unresolved
    deps = {k: d for k, d in db.all("deployment").items() if d.get("state") != "removed"
            and d.get("environment") in environments and grant.sees(d)}
    if not deps:
        return rows, bindings, unresolved
    # Fetch only current release layouts, never iterate through release history.
    refs = list({d["release_id"] for d in deps.values() if d.get("release_id")})
    layouts = dict(db.db.execute(
        "SELECT id,data->'spec' FROM loom_devops.documents "
        "WHERE site_id=%s AND kind='release' AND id=ANY(%s)", (db.site_id, refs)))
    drains = db.all("drain")
    for key, dep in deps.items():
        env = environments[dep["environment"]]
        record = dict(application=dep["project"], deployment=key, environment=dep["environment"])
        try:
            slot = units.slot_for(site, dep)
            layout = layouts[dep["release_id"]]
            replicas = list(units.members(site, dep, dict(spec=layout or {})))
        except (Refusal, KeyError, TypeError, AttributeError):
            unresolved.append(dict(record, reason="部署缺少对应的版本或运行位置"))
            continue
        control = key == site.get("self_deployment_ref") and not standalone
        states = {}
        if control:
            snapshot = units.cluster_snapshot(db, site, dep)
            states = {p["node"]: p["status"] for p in snapshot[0]} if snapshot else {}
        missing = False
        for member in replicas:
            conf = member["config"]
            explicit = (member["item"].get("host") or conf.get("host")
                        or slot.get("host") or env.get("host"))
            if control:
                group = locations.get(member["host"])
            elif explicit and explicit != "local":
                # Explicit placement references are not inferred from display names.
                group = locations.get(explicit)
                if not group:
                    group = "placement:" + explicit
                    if group not in rows:
                        rows[group] = _base("placement-" + digest(explicit)[:20], explicit)
            else:
                candidates = {locations.get(n) for n in pool(env)}
                group = next(iter(candidates)) if len(candidates) == 1 else None
            if not group:
                missing = True
                continue
            row = rows[group]
            if record["environment"] not in row["environments"]:
                row["environments"].append(record["environment"])
            replica = member["replica"]
            status = states.get(replica, dep["state"])
            if drains.get(key, {}).get(replica):
                status = "drained"
            row["instances"].append(dict(record, runtime=True, release_id=dep["release_id"],
                                         unit=member["unit"], replica=replica, status=status))
            local, consumer = conf.get("local", {}), slot.get("consumer", {})
            if (conf.get("provider") == "oic" and local.get("host") and local.get("channel")
                    and consumer.get("channel") == local["channel"] and cfg.get("ois_url")
                    and consumer.get("url", "").rstrip("/") == cfg["ois_url"].rstrip("/")):
                bindings[local["host"], local["channel"]].add(group)
        if missing:
            unresolved.append(dict(record, reason="执行器未绑定，或跨机执行池尚未确认实际落点"))
    return rows, bindings, unresolved


def project(db, site, grant, hosts, enrolled):
    rows, bindings, unresolved = _runtime(db, site, grant)
    instance = site.get("host_management", {}).get("instance_id")
    grouped = defaultdict(list)
    for item in enrolled:
        key = item["host"]
        h = hosts[key]
        item.update(managed=True, runtime=False, executors=[item["executor"]],
                    managed_environments=item["environments"])
        group = h.get("machine")
        if not group and instance and h.get("instance_id") == instance:
            matches = bindings.get((item["oi_host"], None), set()) | bindings.get((item["oi_host"], h.get("channel")), set())
            if len(matches) == 1:
                group = next(iter(matches))
        grouped[group or "enrolled:" + key].append(item)

    for group, same in grouped.items():
        runtime = rows.get(group)
        if not runtime and len(same) == 1:
            rows[group] = same[0]
            continue
        all_rows = same + ([runtime] if runtime else [])
        primary = min(same, key=itemgetter("host"))
        item = rows[group] = dict(primary, runtime=bool(runtime),
                                  environments=sorted({e for r in all_rows for e in r["environments"]}),
                                  executors=sorted({n for r in all_rows for n in r["executors"]}),
                                  instances=[i for r in all_rows for i in r["instances"]])
        if runtime:
            item.update(runtime_online=runtime["online"])
        if len(same) > 1:
            item.update(registrations=same, in_use=any(r["in_use"] for r in same),
                        online=any(r["online"] for r in same), maintenance=all(r["maintenance"] for r in same))
            item["status"] = "maintenance" if item["maintenance"] else "online" if item["online"] else "offline"
    for row in rows.values():
        row["deployment_count"] = len({i["deployment"] for i in row["instances"]})
        if not row["managed"]:
            row["environments"].sort()
            row["in_use"] = bool(row["instances"])
    items = sorted(rows.values(), key=lambda r: (not r["managed"], r["host"]))
    # Binding keys and machine evidence stay inside the Manager.
    matches = {k: rows[next(iter(groups))] for k, groups in bindings.items() if len(groups) == 1}
    return items, matches, unresolved


def discover(raw, matches, linked, pending, enabled):
    by_id = defaultdict(dict)
    if not isinstance(raw, list):
        raise Refusal("ois_unavailable")
    for h in raw:
        if not isinstance(h, dict):
            raise Refusal("ois_unavailable")
        oid, channel = h.get("host_id"), h.get("channel_id")
        if not oid:
            continue
        if not (isinstance(oid, str) and isinstance(channel, str) and channel
                and type(h.get("online")) is bool and isinstance(h.get("name"), str)):
            raise Refusal("ois_unavailable")
        if oid not in linked:
            by_id[oid][channel] = h
    result = []
    for oid, channels in by_id.items():
        live = [c for c, v in channels.items() if v["online"]]
        channel = live[0] if live else next(iter(channels))
        row = dict(host=oid, name=channels[channel]["name"] or oid, online=bool(live))
        target = matches.get((oid, None))
        if not target and (len(live) == 1 or len(channels) == 1):
            target = matches.get((oid, channel))
        if target:
            row.update(runtime_host=target["name"], runtime_host_id=target["host"])
        if oid in pending:
            row["hint"] = "接管中，请跟进原任务"
        elif not live:
            row["hint"] = "请等待设备上线"
        elif len(live) > 1:
            row["hint"] = "有多个在线通道，请先核实设备身份"
        elif target and target["managed"]:
            row["hint"] = "同机已有接管记录"
        elif not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]{0,126}", oid):
            row["hint"] = "设备标识不支持接管"
        elif not enabled:
            row["hint"] = "本站尚未配置接入入口"
        row["can_adopt"] = "hint" not in row
        result.append(row)
    return sorted(result, key=lambda r: (not r["online"], r["name"], r["host"]))
