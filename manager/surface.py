"""Shared operator and agent intents for the application and network catalogs."""
from copy import deepcopy

from manager import edge_control as edge, intake, links, units
from manager.state import Grant, now, page
from sdk.contract import Refusal, digest, fields, label, new, require
from sdk.generate import INTENTS

FORM = {
    "edge_reset": ("edge", ""),
    "line_unbind": ("edge environment", ""),
    "edge_remove": ("edge", ""),
    "record_remove": ("zone name", ""),
    "zone_remove": ("zone", ""),
    "edge_add": ("edge address", "environment transport control_port"),
    "line_bind": ("edge environment", "transport control_port"),
    "zone_add": ("zone", "provider edges wildcard"),
    "record_set": ("zone name edges", ""),
    "route_set": ("port protocol", "route domain edge endpoint path policy weights cert"),
    "route_remove": ("route", ""),
    "app_edit": ("", "display_name description"),
    "github_register": ("repository", "application port " + " ".join(intake.BUILD_FIELDS)),
    "replica": ("replica intent", ""),
}
TRANSPORT_HELP = {
    "wireguard": "wireguard 用 UDP",
    "frp_tcp": "frp_tcp 用 TCP",
    "frp_websocket": "frp_websocket 用 WebSocket over TCP",
    "direct": "direct 仅限 direct_environments，直连不填 control_port",
}
HINT = {
    "edge_reset": "仅在明确要求撤销身份时使用。该节点的全部业务线路会中断，配置保留，需重新安装。",
    "line_unbind": "仅可解除无业务路由引用的节点和环境间的关联。",
    "edge_remove": "只能删除身份未绑定、无线路和解析的节点。",
    "record_remove": "仅移除外部维护记录在站点内的关联。不会改动外部 DNS。",
    "zone_remove": "删除前须显式处理全部解析关联。",
    "edge_add": "edge 填新节点短名，address 填公网 IPv4。关联环境时加 environment。",
    "line_bind": "edge 从 edges 选，environment 从 environments 选。已有线路省略 transport 保留原方式。"
                 "切换可能中断关联路由，先核对影响。用 inspect(view=network) 查现状。",
    "zone_add": "zone 填根域名，edges 填节点名数组，wildcard=true 同时设置根与一级泛解析。provider 默认 external 外部解析，managed 需已授权。",
    "record_set": "name 用 @、* 或相对名称，如 api，edges 是节点名称数组。影响此主机名全部路由。",
    "route_set": "新建不用填 route。域名填 domain 完整名称，裸 IP 仅填 edge 节点名。protocol 用小写 http/https/websocket/tcp/udp，port 是对外端口。policy 可用 round_robin、least_conn 或 weighted 配 weights。https 需要 cert。",
    "route_remove": "只删除选定路由，保留应用、解析和线路。",
    "replica": "从 inspect(view=replicas,deployment=...) 选择 replica 和可执行 intent，drain 摘流、resume 恢复、restart 重启。",
    "github_register": "用 preview(ref, changes={repository: 仓库地址}) 登记，无需环境或域名。登记后用 launch 发布固定快照。" + intake.BUILD_HINT,
}


def _cap(kind):
    if kind in ("app_edit", "github_register"):
        return "save_project"
    if kind.startswith("route_") or kind == "replica":
        return "set_ingress"
    return "manage_network"


def candidates(db, site, grant, kind):
    auth = _cap(kind)
    if not all(grant.has("actions", a) for a in ("status", "preflight", "get_operation", auth)):
        return
    if kind == "edge_reset" and not edge.allowed(grant, "edge_installer"):
        return
    if kind == "app_edit":
        projects = intake._catalog(db)["projects"] if site.get("github") else {}
        for k, row in db.all("project").items():
            if not row.get("removed") and grant.has("projects", k):
                info = dict(application=k, revision=row["revision"])
                source = projects.get(k)
                if (source and source["source"] == row["source"] and grant.has("sources", row["source"])
                        and intake._enabled(grant, source["host"])):
                    info.update(repository=source["repository"], **intake.settings(source))
                yield info
        return
    if kind == "github_register":
        if any(intake._enabled(grant, n) for n in site.get("github", {})):
            yield {}
        return
    if not site.get("edge_control") and kind != "replica":
        return
    if kind in ("edge_add", "line_bind"):
        envs = site["environments"]
        allowed = site["edge_control"].get("environments", envs)
        info = edge.transport_options(site, grant)
        info["environments"] = sorted(env for env in envs if env in allowed
                                      and not envs[env].get("taken_over") and grant.has("environments", env))
        if kind == "line_bind":
            info["edges"] = sorted(e for e in edge.desired(db)["edges"] if grant.has("edges", e))
            if not info["edges"] or not info["environments"]:
                return
        yield info
        return
    if kind.startswith("route_") or kind == "replica":
        for key, row in db.all("deployment").items():
            if row["state"] == "removed" or not grant.sees(row):
                continue
            scope = dict(deployment=key, application=row["project"], environment=row["environment"],
                         revision=row.get("revision"))
            if kind == "route_set":
                eps = units.endpoints(site, row, db.get("release", row["release_id"]))
                scope["endpoints"] = [k for k in eps if grant.has("endpoints", k)]
                if not scope["endpoints"] or row["state"] != "running":
                    continue
                scope["members"] = [m["replica"] for m in units.inventory(
                    db, site, grant, key)["items"] if m["status"] != "drained"]
                scope["ports"] = site["edge_control"].get("ports", [80, 443])
            if kind == "route_remove":
                net = edge.desired(db)
                scope["routes"] = [r["route"] for r in net["routes"].values()
                                   if r["deployment"] == key and edge.permits_route(grant, net, r)]
                if not scope["routes"]:
                    continue
            yield scope
        return
    yield {}


def choices(db, site, grant, kind):
    rev = edge.desired(db)["revision"] if site.get("edge_control") else 0
    for info in candidates(db, site, grant, kind):
        stamp = digest([str(getattr(db, "site_id", "")), grant.actor, site, info, kind, rev])[:26]
        required, optional = FORM[kind]
        hint = HINT.get(kind, "更新应用展示信息，不改变当前运行版本。")
        if kind == "github_register" or kind == "app_edit" and "repository" in info:
            info["build_providers"] = ["devops", "github_actions"]
            if kind == "app_edit":
                optional += " " + " ".join(intake.BUILD_FIELDS)
                hint = "可修改名称、描述或构建设置。更改构建设置时沿用已登记的仓库地址，重新匹配授权并固定新快照，现有部署保持不变。" + intake.BUILD_HINT
        if "transports" in info:
            modes = "，".join(TRANSPORT_HELP[t] for t in info["transports"])
            hint += "新线路省略 transport 使用 default_transport。control_port 是可选的隧道接入口。" + modes + "。"
        yield dict(info, ref="ctl-" + kind + "-" + stamp, intent=kind, title=INTENTS[kind],
                   required=required.split(), optional=optional.split(), parameter="changes",
                   hint=hint)


def options(db, site, grant, args):
    kind = args["intent"]
    rows = []
    for item in choices(db, site, grant, kind):
        if "environments" in item and "environment" in args and args["environment"] not in item["environments"]:
            continue
        if any(item.get(k) != args[k] for k in ("application", "deployment", "environment")
               if k in args and k in item):
            continue
        if kind in ("route_set", "route_remove", "replica", "app_edit") and args.get("query") and not any(
                args["query"].casefold() in str(item.get(k, "")).casefold()
                for k in ("application", "environment", "deployment")):
            continue
        rows.append(item)
    result = page(rows, grant.actor, args)
    result["total"] = len(rows)
    if rows:
        result["hint"] = "用 preview(ref,changes={...}) 填写候选的业务字段。"
    elif kind == "github_register":
        result.update(state="no_match", next="stop", hint="没有获准的 GitHub 登记候选。请站点管理员核对来源策略、资源池和当前身份的登记权限。")
    elif kind == "line_bind":
        result.update(state="no_match", hint="查 inspect(view=network) 核对节点和环境授权。新节点用 edge_add，外部管理的线路不可在此调整。")
    else:
        result.update(state="no_match", hint="请核对授权、已登记的端点或站点接入配置。")
    return result


def _validate_metadata(changes):
    for k, v in changes.items():
        require(isinstance(v, str) and len(v) <= (160 if k == "display_name" else 2048)
                and (k != "display_name" or v.strip()), "invalid_fields")


def _build(db, site, grant, ref, changes):
    kind = ref.split("-")[1]
    require(kind in FORM, "stale_option")
    item = next((r for r in choices(db, site, grant, kind) if ref == r["ref"]), None)
    require(item, "stale_option")
    fields(changes, *FORM[kind])
    scope = {k: item[k] for k in ("deployment", "environment") if k in item}
    if "application" in item:
        scope["project"] = item["application"]
    if kind in ("line_bind", "edge_add", "line_unbind") and "environment" in changes:
        scope["environment"] = label(changes["environment"])
    auth = _cap(kind)
    grant.check(auth, scope)
    store = {}
    if kind == "app_edit":
        require(changes, "empty_change")
        _validate_metadata(changes)
        row = db.get("project", scope["project"])
        row.update(changes, revision=row["revision"] + 1)
        store = {"project": (scope["project"], row)}
    elif kind == "replica":
        key = item["deployment"]
        choice = changes["intent"]
        ident = label(changes["replica"])
        inventory = units.inventory(db, site, grant, key)["items"]
        require(choice in ("drain", "resume", "restart") and any(
            r["replica"] == ident and choice in r["actions"] for r in inventory), "unsupported_replica_action")
        if choice == "restart":
            require(len(inventory) == 1, "unsupported_replica_action")
            return dict(restart=key)
        drains = db.get("drain", key, False) or {}
        drains[ident] = choice == "drain"
        dep = db.get("deployment", key)
        net = edge.desired(db)
        for rule in net["routes"].values():
            if rule["deployment"] == key:
                require(edge.permits_route(grant, net, rule), "route_denied")
                units.backends(site, dep, db.get("release", dep["release_id"]), rule, drains)
        store = {"drain": (key, drains)}
    else:
        net = edge.desired(db)
        before = deepcopy(net)
        dep = db.get("deployment", scope["deployment"]) if scope.get("deployment") else None
        edge.change(db, site, grant, net, kind, changes, dep)
        if net == before:
            return dict(no_change=True)
        net["revision"] += 1
        store["network"] = ("desired", net)
    affected = []
    effect = {}
    if "network" in store:
        if kind in ("edge_add", "line_bind") and changes.get("environment"):
            effect = edge.line_effect(before, net, changes)
        elif additions := links.added_lines(before, net):
            effect = dict(added_lines=additions)
        for rid in set(before["routes"]) | set(net["routes"]):
            if (before["routes"].get(rid) != net["routes"].get(rid) or
                    (kind == "edge_reset" and changes["edge"] in net["routes"][rid]["edges"]) or
                    (kind == "line_bind" and changes["edge"] in net["routes"][rid]["edges"]
                     and changes["environment"] == net["routes"][rid]["environment"])):
                affected.append(rid)
    return dict(action=kind, grant=auth, **scope, bound=store, actor=grant.actor,
                args=dict(ref=ref, changes=changes), affected=sorted(affected), **effect)


def preview(db, actor, args):
    fields(args, "ref changes")
    kind = args["ref"].split("-")[1]
    changes = args["changes"]
    require(type(changes) is dict)
    if kind == "github_register" or kind == "app_edit" and set(intake.BUILD_FIELDS).intersection(changes):
        edit = None
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            item = next((c for c in choices(db, site, grant, kind) if c["ref"] == args["ref"]), None)
            require(item, "stale_option")
            if kind == "app_edit":
                require("repository" in item, "invalid_fields")
                fields(changes, "", " ".join(item["optional"]))
                grant.approved("save_project", dict(project=item["application"]))
                metadata = {k: v for k, v in changes.items() if k not in intake.BUILD_FIELDS}
                _validate_metadata(metadata)
                source = intake._catalog(db)["projects"][item["application"]]
                edit = dict(item, metadata=metadata, source_stamp=digest(source))
        return intake.preview_registration(db, actor, changes, edit=edit)
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        plan = _build(db, site, grant, **args)
        if plan.get("no_change"):
            if kind == "line_bind":
                return dict(state="no_change", hint="线路配置相同，无需提交。用 inspect(view=network) 核验两端状态。")
            return dict(state="no_change")
        if plan.get("restart"):
            from manager.interaction import prepare
            from manager.options import Catalog
            choices_restart = Catalog(db, site, grant).options(dict(intent="restart", deployment=plan["restart"]))
            require(choices_restart["items"], "unsupported_replica_action")
            return prepare(db, site, grant, dict(ref=choices_restart["items"][0]["ref"]))
        key = new("ctl")
        db.put("plan", key, dict(plan, expires_at=now()+300000, plan_ref=key, signature=digest(plan)))
        response = dict(state="ready", title=INTENTS[kind], intent=kind, plan_ref=key, expires_in_seconds=300,
                        approval="approved" if edge.allowed(grant, plan["grant"]) else "pending",
                        changes=args["changes"], affected_routes=plan["affected"])
        if "line" in plan:
            response["line"] = plan["line"]
            if plan["affected"]:
                response["hint"] = "切换可能中断这些路由的长连接。请先确认影响范围，需连续服务时先准备独立备用线路。"
        if "added_lines" in plan:
            response.update(added_lines=plan["added_lines"], hint="本次同时增加回源线路。请核对连接方式及所需端口。")
        return response


def apply(db, actor, args):
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        ref = args["plan_ref"]
        saved = db.get("plan", ref)
        require(saved["actor"] == actor, "denied")
        grant.check("get_operation", saved)
        grant.approved(saved["grant"], {k: saved[k] for k in ("environment", "project", "deployment") if k in saved})
        if saved.get("operation_id"):
            return db.get("operation", saved["operation_id"])
        require(saved["expires_at"] >= now(), "plan_expired")
        require(not db.pending(), "busy")
        plan = _build(db, site, grant, **saved["args"])
        require(digest(plan) == saved["signature"], "stale_plan")
        for kind, (key, row) in plan["bound"].items():
            db.put(kind, key, row)
        if plan["action"] in ("edge_remove", "edge_reset"):
            db.forget_edge(plan["args"]["changes"]["edge"])
        operation = new("op")
        receipt = dict(actor=actor, operation_id=operation, plan_ref=ref,
                       action=plan["action"], created=now(), finished=now(), status="succeeded",
                       steps=[dict(at=now(), step="definition_committed")],
                       affected_routes=plan["affected"], changes=plan["args"]["changes"],
                       **{k: plan[k] for k in ("project", "environment", "deployment") if k in plan})
        if "network" in plan["bound"]:
            receipt.update(revision=plan["bound"]["network"][1]["revision"],
                           hint="配置已登记。用 inspect(view=network) 核验；尚未证明公网可用。")
            if "line" in plan:
                receipt["line"] = plan["line"]
                receipt["hint"] = "线路配置已登记。用 inspect(view=network) 核对节点、环境、线路方式和状态，再验证业务响应。"
            if "added_lines" in plan:
                receipt["added_lines"] = plan["added_lines"]
            if plan["action"] == "edge_add":
                receipt["hint"] = "请操作者在新节点执行控制台的一次性安装命令。" + receipt["hint"]
        db.put("plan", ref, dict(saved, operation_id=operation))
        db.put("operation", operation, receipt)
        return receipt
