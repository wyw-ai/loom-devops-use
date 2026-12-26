"""Operator and OI entry points. No decisions based on the user's wording."""
from manager import api, intake
from manager.options import Catalog
from manager.plan import preview, proposal
from manager.state import Grant, now
from sdk.contract import CHANGES, Refusal, check, fields, label, require
from sdk.generate import TOOLS

EDITABLE = {
    "save_project": "manifest",
    "build": "revision",
    "publish": "revision domain bindings ingress",
    "deploy": "domain bindings ingress",
    "change_runtime": "replicas",
    "set_ingress": "domain add update remove",
    "set_policy": "changes",
    "backup": "data",
    "restore": "data backup_id destination",
}
HINT = {
    "approval_required": "需要站点批准，不能自行确认。",
    "read_only": "当前身份只可预览，联系有相应变更权限的操作者。",
    "invalid_path": "检查来源内的清单路径，登记时可指定 manifest。",
    "binding_required": "按 dependency 与候选补充 bindings。存在多解时先询问。",
    "missing_resource": "环境中没有可用的授权供给，请先核对能力、授权或部署提供方。不要改用其他环境。",
    "dependency_in_use": "仍有使用者或未处置的分配，请先核对环境内的资源关系。",
    "allocation_review_required": "需要先核对原有分配、数据归属与提供方，不能改用空资源。",
    "binding_unavailable": "原绑定当前不可用，请核对提供方、授权和健康状态。",
    "quota_exceeded": "容量不足，请先核对环境配额和已有分配。",
    "stale_option": "候选已失效，重新查 options。",
    "stale_plan": "站点或部署已有变化，重新查询并核对后再预览。",
    "no_active_backends": "至少保留一个可接流量的副本。先恢复摘流副本或移除入口。",
    "listener_required": "站点没有唯一默认监听。请先确认是否仅发布内网，再用 route_set 选择协议和端口。",
    "zone_missing": "请先登记此根域名或选择已登记域名。",
    "dns_record_missing": "请先用 record_set 为此名称分配公网节点。",
    "remove_routes_first": "请先核对公开入口，在批准后移除关联路由再下线。",
    "review_traffic_weights": "副本集合与权重不符。请先确认新权重或调整为轮询，再变更副本数。",
    "endpoint_unavailable": "新版不再提供已公开的端点。请先迁移或关闭相关路由。",
    "source_denied": "核对来源是否已获授权。",
    "invalid_fields": "只填写此项变更需要的业务选项，目标由引用确定。",
}


def prepare(db, site, grant, args):
    catalog = Catalog(db, site, grant)
    item, action, inputs, create = catalog.select(args["ref"])
    values = {k: v for k, v in args.items() if k != "ref"}
    allowed = EDITABLE.get(action, "").split()
    if create:
        allowed.append("manifest")
    fields(values, "", " ".join(allowed))
    if create and "manifest" in values:
        create["manifest"] = values.pop("manifest")
    if "domain" in values:
        require(not {"ingress", "add", "update", "remove"}.intersection(values), "invalid_fields")
        values["add" if action == "set_ingress" else "ingress"] = [dict(domain=values.pop("domain"))]
    inputs.update(values)
    if "revision" in values:
        require(values["revision"] in item["revisions"], "unknown_revision")
    if create:
        check("save_project", create, True)
    check(action, inputs, True)
    result = dict(title=item["title"], application=item["application"], intent=item["intent"])
    for k in ("environment", "name", "deployment", "source", "release_id", "current_release",
              "requires_digest_approval"):
        if k in item:
            result[k] = item[k]
    if "revision" in item:
        result["revision"] = inputs.get("revision", item["revision"])
    if item.get("readonly"):
        return dict(result, state="blocked", code="read_only")
    result.update(preview(db, site, grant, dict(action=action, input=inputs), registration=create))
    if result.pop("needs_allocation", False):
        choices = catalog.supply_options(item["environment"], item["name"], result["required_capabilities"])
        if not choices:
            result.update(next="stop", hint="当前环境没有满足全部条件的授权供给。请说明缺项或容量，"
                          "等待资源就绪，不要猜绑定或改用其他环境。")
        else:
            result.update(supply_options=choices, next="confirm_provider",
                          hint="获准的提供方需要单独部署。先确认额外资源和运行成本，获准后预览提供方，"
                               "待就绪后重新预览原申请。")
    if result["state"] == "ready":
        result["next"] = ("apply" if result["approval"] == "approved" else "await_approval")
    return result


def apply(db, actor, args):
    check("publish", args)
    ref = args["plan_ref"]
    if ref.startswith("ctl-"):
        from manager import surface
        return surface.apply(db, actor, args)
    if ref.startswith("reg-"):
        return intake.register(db, actor, args)
    if ref.startswith("git-"):
        return intake.publish(db, actor, dict(plan_ref=ref))
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        plan = db.get("plan", ref)
        require(plan["actor"] == actor, "denied")
        grant.check("get_operation", plan)
        action = plan["action"]
        if action == "register_and_publish":
            require(plan["expires_at"] >= now(), "plan_expired")
            data = plan["registration"]
            grant.approved("save_project", data)
            record = proposal(db, site, grant, "save_project", data)["bound"]["record"]
            # Accept re-runs proposal with this record and compares the full
            # fingerprint. Any refusal rolls back registration and plan together.
            action = "publish"
            db.put("project", plan["project"], record)
            db.put("plan", ref, dict(plan, action=action))
        require(action in CHANGES, "denied")
        return api.accept(db, site, grant, action, args, None)


def public_names(row):
    out = dict(row)
    if "project" in out:
        out["application"] = out.pop("project")
    for name in ("target", "registration"):
        if isinstance(out.get(name), dict) and "project" in out[name]:
            out[name] = public_names(out[name])
    if out.get("deployed") is False and out.get("release_id"):
        out.update(next="await_digest_approval",
                   hint="仅构建完成。待制品获批后用 options(intent=reuse) 选择此 release_id 和原位置，再预览。")
    if out.get("kind") == "project":
        out["kind"] = "application"
    return out


def observe(db, actor, action, args):
    args = args.copy()
    if action == "inspect" and args.keys() <= {"query", "limit", "cursor"}:
        page = api.call(db, actor, "discover", args)
        page["items"] = [public_names(r) for r in page["items"]]
        return page
    target = {k: args.pop(k) for k in ("application", "environment", "deployment") if k in args}
    require(len(target) == 1, "bad_target")
    if "application" in target:
        target["project"] = target.pop("application")
    if action == "history":
        data = api.call(db, actor, "history", dict(target=target, **args))
        if "items" in data:
            return dict(data, items=[public_names(r) for r in data["items"]])
        return public_names(data)
    fields(args, "", "updates")
    if "updates" in args:
        require(type(args["updates"]) is bool and "deployment" in target)
    if args.get("updates"):
        return api.call(db, actor, "check_updates", target)
    return public_names(api.call(db, actor, "status", dict(target=target)))


def interact(db, actor, action, args, request=None):
    require(action in TOOLS, "unknown_action")
    schema = TOOLS[action]["input_schema"]
    fields(args, " ".join(schema["required"]), " ".join(schema["properties"]))
    if action == "inspect" and args.get("view"):
        from manager import edge_control, units, surface
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            if args["view"] == "replicas":
                fields(args, "view deployment")
                return units.inventory(db, site, grant, args["deployment"])
            fields(args, "view", "environment application deployment query")
            require(args["view"] == "network", "invalid_input")
            result = edge_control.inspect(db, site, grant, args)
            result["intents"] = [k for k in surface.FORM if grant.has("actions", surface._cap(k))
                                 and (k != "edge_reset" or result["can_issue_installer"])
                                 and (k in ("app_edit", "github_register", "replica") or site.get("edge_control"))]
            return result
    if action == "diagnose" and args.get("view") in ("traffic", "replica_logs"):
        from manager import edge_control, units
        if args["view"] == "replica_logs":
            return units.details(db, actor, args)
        site = db.site()
        return edge_control.traffic(db, site, Grant(site, actor), args)
    if action == "preview" and label(args["ref"]).startswith("ctl-"):
        from manager import surface
        try:
            return surface.preview(db, actor, args)
        except Refusal as error:
            if error.code == "denied":
                raise
            return dict(state="blocked", code=error.code, hint=HINT.get(error.code,
                        "按 options 的 required、optional 和 hint 填写 changes，核对站点权限及约束。"),
                        **{k:v for k,v in error.details.items() if k in ("missing","extra")})
    if action == "preview" and (label(args["ref"]).startswith("connect-") or
                                args["ref"].split("-")[-1].startswith("git")):
        if args["ref"].startswith("connect-"):
            fields(args, "ref repository", "domain application port")
        else:
            fields(args, "ref", "domain")
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            _, verb, target, _ = Catalog(db, site, grant).select(args["ref"])
            require(verb == "publish_github", "stale_option")
        draft = {k: v for k, v in args.items() if k != "ref"}
        draft.update(target)
        if "application" in draft:
            draft["project"] = label(draft.pop("application"))
        result = public_names(intake.preview(db, actor, draft))
        if "plan_ref" in result and result.get("state", "ready") == "ready":
            result.setdefault("state", "ready")
            result.setdefault("approval", "approved")
            result["next"] = "apply" if result["approval"] == "approved" else "await_approval"
        return result
    if action in ("options", "preview"):
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            if action == "options":
                return Catalog(db, site, grant).options(args)
            try:
                result = prepare(db, site, grant, args)
            except Refusal as error:
                if error.code == "denied":
                    raise
                result = dict(state="blocked", code=error.code,
                              **{k: v for k, v in error.details.items() if k in ("missing", "extra", "dependency", "candidates")})
            if result.get("code") in HINT:
                result.setdefault("hint", HINT[result["code"]])
            return public_names(result)
    if action == "apply":
        return public_names(apply(db, actor, args))
    if action in ("history", "inspect"):
        return observe(db, actor, action, args)
    return public_names(api.call(db, actor, action, args, request))
