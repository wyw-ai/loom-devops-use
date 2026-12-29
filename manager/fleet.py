"""Explicit host membership. OIS presence alone never admits an executor."""
from collections import defaultdict
import re
import secrets

from manager.state import Grant, now
from sdk.contract import Refusal, digest, fields, label, new, require

TASKS = ("host_join", "host_environment", "host_link", "host_unlink", "host_maintenance",
         "host_resume", "host_remove", "host_scale")
LIVE = ("waiting", "running")
HINT = {
    "runtime_readonly": "该主机尚未接管。管理附加副本前请在主机详情选择可接管的 OIC 连接。",
    "host_configuration": "先配置控制端地址、OIS 实例、签发身份和 OIC 下载包。",
    "ois_unavailable": "无法核对 OIS 身份，请检查控制端到 OIS 的连接。",
    "host_in_use": "请先迁移承载的实例或等待执行任务完成。",
    "host_not_ready": "请核对主机心跳、用途、维护状态和环境归属。",
    "host_capacity": "请核对剩余容量和本机可回收的副本数，目标总数应有变化。",
    "host_duplicate": "该设备已纳管或正在接入，无需重复安装。",
    "deployment_not_portable": "需要健康的无状态部署及当前版本对应的跨机运行配置。",
    "host_conflict": "环境、主机、部署或任务已变化，请重新预览。",
    "expired": "安装邀请已过期，请重新接入。",
    "executor_timeout": "尚未核实执行结果，请先核查原主机。",
}


def handles(action, args):
    return (action == "inspect" and args.get("view") == "hosts" or
            action == "options" and args.get("intent") in TASKS or
            action in ("preview", "apply", "get_operation") and
            any(str(args.get(k, "")).startswith("fleet-") for k in
                ("ref", "plan_ref", "operation_id")))


def live(job):
    if job["status"] in LIVE and job["expires_at"] <= now():
        code = "executor_timeout" if job["intent"] == "host_scale" else "expired"
        job.update(status="expired", code=code, hint=HINT[code])
    return job["status"] in LIVE


def receipt(job, follow=False):
    pending = live(job)
    out = {k: job[k] for k in ("operation_id", "intent", "status", "host", "environment",
                               "name", "deployment", "replicas", "code", "hint", "expires_at")
           if job.get(k) is not None}
    if follow and pending:
        out["follow_up"] = dict(action="get_operation", operation_id=job["operation_id"])
    return out


def online(host):
    return host.get("last_seen", 0) > now() - 60000


def active(db):
    return {k: v for k, v in db.all("fleet_host").items() if not v.get("removed")}


def instances(db, key=None):
    return [v for v in db.all("fleet_instance").values() if not v.get("retired") and (key is None or v["host"] == key)]


def permitted(g, host):
    return all(g.sees(dict(environment=e)) for e in host["environments"])


def base_count(db, dep, site):
    from manager.units import members
    release = db.get("release", dep["release_id"])
    local = list(members(site, dep, release))
    # A placement profile specifies just one workload. Do not count a Compose
    # sidecar as another copy, or assume a fixed Docker pool has one member.
    require(not dep.get("handed_off") and len({row["unit"] for row in local}) == 1
            and len(local) == dep.get("replicas", len(local)), "deployment_not_portable")
    return len(local)


def deployment(db, cfg, key, *, retiring=(), site=None, remote=None):
    from manager import units
    dep = db.get("deployment", key)
    profile = cfg.get("deployments", {}).get(key, {})
    release = dep.get("release_id")
    require(dep.get("state") == "running" and dep.get("health") in ("healthy", "ok", "ready")
            and release and profile.get("release_id") == release and profile.get("stateless") is True
            and profile.get("runtime") in ("docker", "static"), "deployment_not_portable")
    if profile["runtime"] == "docker":
        require(re.fullmatch(r"[a-z0-9][a-z0-9_./:-]*@sha256:[0-9a-f]{64}", profile.get("image", ""))
                and type(profile.get("port")) is int and 0 < profile["port"] < 65536
                and profile.get("health", "").startswith("/"), "deployment_not_portable")
    else:
        require(isinstance(profile.get("content"), str) and len(profile["content"].encode()) <= 65536,
                "deployment_not_portable")
    extras = units.remote_members(units.remote_index(db) if remote is None else remote, dep)
    require(all(v["status"] == "running" or v["replica"] in retiring for v in extras), "host_conflict")
    return dict(runtime=profile["runtime"], application=dep["project"], deployment=key, environment=dep["environment"],
                replicas=base_count(db, dep, site if site is not None else db.site()) + len(extras),
                release_id=release), profile


def inventory(db, site, grant, *, discovery=None):
    from manager import host_inventory, host_join, units
    cfg = site.get("host_management", {})
    hosts = active(db)
    placements = instances(db)
    remote = units.remote_index(db, hosts=hosts, placements=placements)
    in_use = {r["host"] for r in placements}
    visible = defaultdict(list)

    def may_read(row):
        return grant.has("actions", "status") and grant.sees(dict(row, project=row["application"]))

    for r in placements:
        if may_read(r):
            visible[r["host"]].append({k: r[k] for k in ("application", "deployment", "environment",
                                                        "release_id", "replica", "status")})
    items = []
    for key, h in hosts.items():
        if not permitted(grant, h):
            continue
        row = {k: h[k] for k in ("host", "name", "source", "maintenance", "environments",
                                 "platform", "resources", "last_seen", "executor", "capabilities")}
        connected = online(h)
        # A sibling executor on this machine cannot attest to this registration's replicas.
        for replica in visible[key]:
            replica["registration"] = key
            if not connected:
                replica["status"] = "unavailable"
        row.update(online=connected, in_use=key in in_use, instances=visible[key],
                   status="maintenance" if h["maintenance"] else "online" if connected else "offline")
        items.append(row)
    jobs = [receipt(j) for j in db.all("fleet_job").values() if j["actor"] == grant.actor
            and (may_read(j) if j.get("deployment") else grant.sees(j))][:50]
    available = []
    connected_hosts = {row["host"] for row in items if row["online"]}
    for key, profile in cfg.get("deployments", {}).items():
        try:
            # A host may retire its own failed placements. Never offer that
            # deployment for expansion elsewhere while health is unresolved.
            failed = [r for r in remote.get(key, ()) if r["status"] != "running"
                      or r["release_id"] != profile.get("release_id")]
            if failed and (failed[0]["host"] not in connected_hosts
                           or len({r["host"] for r in failed}) != 1):
                continue
            view, _ = deployment(db, cfg, key, site=site, remote=remote,
                                 retiring=[r["replica"] for r in failed])
            if failed:
                view["shrink_only_host"] = failed[0]["host"]
            if may_read(view):
                available.append(view)
        except Refusal:
            continue
    items, matches, unresolved = host_inventory.project(db, site, grant, hosts, items)
    enabled = host_join.configured(cfg)
    local_executor = any(row["source"] == "local_executor" for row in items)
    if discovery is not None:
        instance = cfg.get("instance_id")
        discovery.update(matches=matches, enabled=enabled,
                         linked={h["oi_host"]: h for h in hosts.values() if instance and h.get("instance_id") == instance},
                         pending={j["oi_host"] for j in db.all("fleet_job").values() if j.get("oi_host")
                                  and j.get("instance_id") == instance and live(j)})
    return dict(items=items, jobs=jobs, deployments=available, unresolved=unresolved,
                summary=dict(hosts=len(items), discovered=0, unconfirmed=0, managed=sum(bool(h["managed"]) for h in items),
                             deployments=len({i["deployment"] for h in items for i in h["instances"]}),
                             instances=sum(len(h["instances"]) for h in items)),
                guidance="items 按机器归并，instances 为部署实例。只用已接管的 host 或 registrations[].host 管理附加副本。"
                         "查 OIC 连接用 inspect(view=hosts,query=主机 host)。hosts 含仅发现的已确认机器，另列 unconfirmed 待核实记录，不计入主机数。",
                environments=sorted(e for e in site.get("environments", {}) if grant.has("environments", e)),
                enabled=enabled, hint="" if enabled else
                "本站使用内置执行器。接入其他主机时再配置远程接入服务。" if local_executor else HINT["host_configuration"])


def scope(grant, target):
    # A new empty environment cannot be in the scoped grant list yet.
    if target.get("intent") == "host_environment" and grant.has("actions", "manage_hosts"):
        return {}
    return target


def check(db, site, g, target, changes):
    from manager import host_inventory, host_join
    kind = target["intent"]
    env = target.get("environment")
    key = target.get("node")
    cfg = site.get("host_management", {})
    g.check("manage_hosts", scope(g, target))
    if env:
        label(env)
    if kind == "host_environment":
        require(env and not changes and env not in site.get("environments", {}), "host_conflict")
        return dict(environment=env)
    require(not env or env in site.get("environments", {}), "host_conflict")
    jobs = [j for j in db.all("fleet_job").values() if live(j)]
    if kind == "host_join":
        fields(changes, "", "name capabilities source oi_host")
        require(host_join.configured(cfg), "host_configuration")
        name = changes.get("name") or "Server"
        source = changes.get("source", "script")
        caps = changes.get("capabilities", ["docker"])
        require(isinstance(name, str) and 0 < len(name.strip()) <= 80
                and source in ("script", "offline", "ois") and type(caps) is list
                and 0 < len(caps) <= 16 and all(label(c) for c in caps))
        oi = changes.get("oi_host")
        require((source == "ois" and label(oi)) or (source != "ois" and oi is None))
        if oi:
            group = host_inventory.peers(cfg, {oi})
            require(not any(h.get("oi_host") in group and h.get("instance_id") == cfg["instance_id"]
                            for h in list(active(db).values()) + jobs), "host_duplicate")
        return dict(name=name.strip(), auto_name=not changes.get("name"),
                    source=source, capabilities=sorted(set(caps)), oi_host=oi,
                    instance_id=cfg["instance_id"], config=digest(cfg))
    require(not label(key).startswith(("runtime-", "placement-", "discovered-")), "runtime_readonly")
    h = db.get("fleet_host", key)
    require(not h.get("removed") and permitted(g, h), "denied")
    running = instances(db, key)
    busy = any(j.get("host") == key for j in jobs)
    result = dict(host=key, name=h["name"], revision=h["revision"])
    if kind == "host_scale":
        fields(changes, "replicas")
        dep = label(target.get("deployment"))
        require(not any(op.get("deployment") == dep for op in db.pending().values()), "host_in_use")
        owned = sorted(row["replica"] for row in running if row["deployment"] == dep)
        d, profile = deployment(db, cfg, dep, retiring=owned)
        require(type(changes["replicas"]) is int)
        count = changes["replicas"]
        delta = count - d["replicas"]
        g.check("manage_hosts", dict(d, project=d["application"]))
        require((not env or d["environment"] == env) and d["environment"] in h["environments"]
                and online(h) and (delta < 0 or not h["maintenance"]) and h["instance_id"] == cfg.get("instance_id")
                and (delta < 0 or profile["runtime"] != "docker" or "docker" in h["capabilities"]), "host_not_ready")
        require(not busy and not any(j.get("deployment") == d["deployment"] for j in jobs), "host_in_use")
        if delta > 0:
            require(all(row["status"] == "healthy" for row in running if row["deployment"] == dep),
                    "host_not_ready")
        require(-len(owned) <= delta < 0 or 0 < delta <= min(64, cfg.get("capacity", 8) - len(running)),
                "host_capacity")
        result["retire"] = owned[:max(-delta, 0)]
        result.update(d, replicas=count, previous=d["replicas"], profile=digest(profile))
    else:
        require(not changes and not busy, "host_in_use")
        if kind in ("host_link", "host_unlink"):
            require(env and ((env in h["environments"]) == (kind == "host_unlink")), "host_conflict")
            require(not any(i["environment"] == env for i in running), "host_in_use")
        if kind == "host_remove":
            require(not running, "host_in_use")
    return result


def accept(db, cfg, actor, target, result):
    op = new("fleet-op")
    kind = target["intent"]
    env = target.get("environment")
    job = dict(result, actor=actor, operation_id=op, status="succeeded", intent=kind)
    if env:
        job.update(environment=env)
    extra = {}
    if kind == "host_environment":
        db.put("fleet_environment", env, dict(created_by=actor))
    elif kind == "host_join":
        token = secrets.token_urlsafe(32)
        job.update(host=new("server"), status="waiting", ticket=digest(token), expires_at=now()+900000,
                   hint="把命令原样交给用户执行，立即结束本轮。就绪会自动续接，不必请用户回报。")
        url = cfg["url"].rstrip("/") + "/host-join/" + op + "/" + token
        extra.update(download_url=url, command="curl -fsS '" + url + "' | python3 -I -")
        if result["source"] == "ois":
            job["hint"] = "在所选设备设置 LOOM_OIC_CONFIG 指向现有 OIC 配置，再执行命令。请勿另建身份。"
    elif kind == "host_scale":
        db.put("fleet_queue", result["host"], dict(operation_id=op))
        job.update(status="waiting", expires_at=now()+900000,
                   hint="已提交给目标执行器，等待健康回执后自动续接。")
    else:
        h = db.get("fleet_host", result["host"])
        h["revision"] += 1
        if kind == "host_link":
            h["environments"].append(env)
        elif kind == "host_unlink":
            h["environments"].remove(env)
        elif kind == "host_remove":
            h.update(removed=True)
        else:
            h.update(maintenance=kind == "host_maintenance")
        db.put("fleet_host", h["host"], h)
    db.put("fleet_job", op, job)
    return dict(receipt(job, True), **extra)


def _inspect(db, actor, args, *, inspect_all=False):
    from manager import host_inventory, host_join, machine
    fields(args, "view", "include_devices query")
    require(type(args.get("include_devices", True)) is bool)
    query = label(args["query"]) if "query" in args else None
    discovery = {}
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        local = machine.local_environment(site)
        if local and not grant.has("actions", "manage_hosts"):
            # Read-only status includes this installation's own placements.
            # Never expose other enrollments, jobs, OIC credentials or discovery.
            grant.check("status", dict(environment=local))
            rows, _, unresolved = host_inventory.project(
                db, {"standard_oi": site["standard_oi"], "environments": {local: site["environments"][local]}},
                grant, {}, [])
            items = [row for row in rows if row["host"] == "runtime-local"]
            for row in items:
                row.update(connection_count=0, connections=[])
            return dict(items=[row for row in items if query is None or row["host"] == query],
                        environments=[local], jobs=[], deployments=[], discovery="skipped", enabled=False,
                        summary=dict(hosts=len(items), managed=0, discovered=0, unconfirmed=0,
                                     deployments=sum(row["deployment_count"] for row in items),
                                     instances=sum(len(row["instances"]) for row in items)),
                        unresolved=unresolved, hint="本机执行器和已授权的运行实例可供查看。")
        grant.check("manage_hosts", {})
        cfg = site.get("host_management", {})
        result = inventory(db, site, grant, discovery=discovery)
    # Never wait for a remote control plane while holding the database writer lock.
    raw = []
    try:
        if not args.get("include_devices", True):
            result["discovery"] = "skipped"
        elif host_join.configured(cfg, discovery=True):
            raw = host_join.ois(cfg).get("hosts")
            result.update(discovery="ok")
        elif host_join.catalog_configured(cfg):
            raw = host_join.ois_catalog(cfg)
            result.update(discovery="partial", devices_hint="只读目录仅展示可见的 OIC 连接，在线状态依据应用就绪情况。")
        else:
            result.update(discovery="unconfigured", devices_hint="尚未配置 OIC 连接发现。")
        host_inventory.attach(result, cfg, raw, query, **discovery, inspect_all=inspect_all)
    except Refusal:
        result.update(discovery="unavailable", devices_hint=HINT["ois_unavailable"])
        host_inventory.attach(result, cfg, [], query, **discovery, inspect_all=inspect_all)
    return result


def _adoption_target(db, actor, args):
    """Check the selected OIS device before issuing an installer. Claim checks again."""
    changes = args.get("changes")
    if not isinstance(changes, dict) or changes.get("source") != "ois":
        return None
    choice = db.get("fleet_choice", label(args.get("ref")))
    require(choice["actor"] == actor and choice["expiry"] > now(), "denied")
    if choice["target"]["intent"] != "host_join":
        return None
    site = db.site()
    Grant(site, actor).check("manage_hosts", choice["target"])
    # Reads OIS outside the writer transaction. Never infer admission from a display match.
    oid = label(changes.get("oi_host"))
    instance = site.get("host_management", {}).get("instance_id")
    if any(h.get("oi_host") == oid and h.get("instance_id") == instance for h in active(db).values()):
        return dict(state="blocked", code="host_duplicate", hint=HINT["host_duplicate"])
    snapshot = _inspect(db, actor, dict(view="hosts"), inspect_all=True)
    if snapshot["discovery"] == "unavailable":
        return dict(state="blocked", code="ois_unavailable", hint=HINT["ois_unavailable"])
    if not snapshot["enabled"]:
        return dict(state="blocked", code="host_configuration", hint=HINT["host_configuration"])
    devices = [d for row in snapshot["items"] for d in row["connections"] if d["host"] == oid]
    device = next((d for d in devices if d["can_adopt"]), devices[0] if devices else {})
    if not device.get("can_adopt"):
        return dict(state="blocked", code="host_not_ready",
                    hint=device.get("hint") or "未找到所选 OIC 连接，请刷新主机详情。")
    return None


def interact(db, actor, action, args):
    if action == "inspect":
        return _inspect(db, actor, args)
    if action == "preview" and (blocked := _adoption_target(db, actor, args)):
        return blocked
    with db.atomic():
        site = db.site()
        g = Grant(site, actor)
        g.check("manage_hosts", {})
        cfg = site.get("host_management", {})
        if action == "options":
            fields(args, "intent", "environment node deployment")
            g.check("manage_hosts", scope(g, args))
            if args["intent"] == "host_scale":
                fields(args, "intent node deployment", "environment")
            elif args["intent"] == "host_join":
                fields(args, "intent", "environment")
            elif args["intent"] == "host_environment":
                fields(args, "intent environment")
            elif args["intent"] in ("host_link", "host_unlink"):
                fields(args, "intent node environment")
            else:
                fields(args, "intent node")
            ref = new("fleet-choice")
            kind = args["intent"]
            db.put("fleet_choice", ref, dict(actor=actor, target=args, expiry=now()+600000))
            optional = ["name", "capabilities", "source", "oi_host"] if kind == "host_join" else []
            hint = {
                "host_join": "先查 inspect(view=hosts)，再用 query=主机 host 查详情。选 connections 中 can_adopt=true 的连接，用 changes={source:ois,oi_host:连接的 host}，在该机以现有 OIC 核验。新机用默认脚本。capabilities 可选 docker、python、build、edge、workspace。",
                "host_scale": "preview(ref,changes={replicas:目标总数})。只增减此主机的附加副本。",
            }.get(kind, "用 preview(ref) 核对影响。")
            return dict(items=[dict(args, ref=ref, parameter="changes", optional=optional,
                                    required=["replicas"] if kind == "host_scale" else [])], hint=hint)
        elif action == "get_operation":
            if "plan_ref" in args:
                plan = db.get("fleet_plan", label(args["plan_ref"]))
                require(plan["actor"] == actor, "denied")
                if "operation_id" not in plan:
                    return dict(status="unsubmitted")
                key = plan["operation_id"]
            else:
                key = label(args["operation_id"])
            job = db.get("fleet_job", key)
            require(job["actor"] == actor and g.sees(dict(job, project=job.get("application"))), "denied")
            return receipt(job)
        elif action == "preview":
            fields(args, "ref", "changes")
            choice = db.get("fleet_choice", label(args["ref"]))
            require(choice["actor"] == actor and choice["expiry"] > now(), "denied")
            changes = args.get("changes", {})
            try:
                data = check(db, site, g, choice["target"], changes)
            except Refusal as exc:
                if exc.code == "denied":
                    raise
                return dict(state="blocked", code=exc.code, hint=HINT.get(exc.code, "请核对候选及参数。"))
            ref = new("fleet-plan")
            db.put("fleet_plan", ref, dict(choice, changes=changes, snapshot=digest(data)))
            approved = g.local or g.has("approvals", "manage_hosts")
            impact = dict(choice["target"], **changes)
            for key in ("name", "capabilities", "source", "application", "previous", "release_id"):
                if key in data:
                    impact[key] = data[key]
            return dict(state="ready", plan_ref=ref, approved=approved, impact=impact,
                        approval="approved" if approved else "required",
                        hint="接管已有设备需在该机设置 LOOM_OIC_CONFIG 指向原 OIC 配置并完成在线验证。"
                        if data.get("source") == "ois" else "仅变更选择的主机或环境。已获用户同意时可执行 apply。")
        else:
            fields(args, "plan_ref confirm")
            require(args["confirm"] is True)
            ref = label(args["plan_ref"])
            plan = db.get("fleet_plan", ref)
            require(plan["actor"] == actor, "denied")
            g.approved("manage_hosts", scope(g, plan["target"]))
            if plan.get("operation_id"):
                return receipt(db.get("fleet_job", plan["operation_id"]), True)
            require(plan["expiry"] > now(), "expired")
            data = check(db, site, g, plan["target"], plan["changes"])
            require(plan["snapshot"] == digest(data), "host_conflict")
            out = accept(db, cfg, actor, plan["target"], data)
            db.put("fleet_plan", ref, dict(plan, operation_id=out["operation_id"]))
            return out
