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
    "publish": "revision domain bindings state_mounts ingress",
    "deploy": "domain bindings state_mounts ingress",
    "change_runtime": "replicas rolling",
    "set_ingress": "domain add update remove",
    "set_policy": "changes",
    "backup": "data",
    "restore": "data backup_id destination",
}
APP_SETUP = ("请管理员在「设置 → GitHub App 绑定」核对所属账号或组织，在应用中粘贴地址验证权限。若需单独配置后台取件，参考 github-use 安装向导"
             "（https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md），"
             "仅选择所需仓库，再由站点管理员绑定。支持 CI 交付的服务也可请管理员接入主干 CI 签收"
             "（loom-devops-use 的 docs/update-sources.md#server-ci）。请勿提供个人凭据。")
PERSONAL_LOGIN = ("请本人在已绑定的 RA 或管理台连接个人 GitHub，无需自建 GitHub App。若无登录入口，"
                  "请站点管理员为当前身份启用个人授权。勿向 Agent 提供令牌或设备码。")
APP_APPROVAL = "组织仓库可能需要组织所有者批准。勿向 Agent 提供令牌或设备码。"
RUNTIME_HINTS = {
    "runtime_download_failed": "请检查执行器能否下载指定版本的运行工具。Check the executor's access to the pinned release asset.",
    "runtime_digest_mismatch": "运行工具校验失败，已停止构建。请核对可信版本的 SHA-256。Verify the SHA-256 against the trusted release before retrying.",
    "runtime_platform_unavailable": "该运行工具不支持当前系统或架构。Choose an executor with a supported OS and CPU architecture.",
}
HINT = {
    **RUNTIME_HINTS,
    "host_in_use": "主机扩缩容进行中，请先核实原操作。",
    "remote_replicas_active": "请先通过主机管理收回跨机副本，再变更原部署。",
    "group_frozen": "原组合已拆分，禁止整组写入。请在独立应用中核对版本。",
    "adoption_blocked": "接管核对未通过，请检查部署详情中的差异和回退条件。",
    "live_state_changed": "运行实例已变化。请在执行宿主重新核对，勿沿用原计划。",
    "source_binding_conflict": "关联的运行版本与目标来源不匹配，请核实制品回执。",
    "github_port_required": "无法确定唯一的监听端口，请确认后补充 port。",
    "application_selection_required": "仓库包含多个应用。请按 candidates 选择 application 后重新预览，github_register 填 changes.application，connect 填 application。不要同时发布无关应用。",
    "invalid_application_manifest": "请检查仓库中的清单路径、格式和服务归属。显式声明有误时不能改用自动推断。可用 docs(query='invalid_application_manifest') 查约定。",
    "deployment_inputs_required": "需要补齐运行配置或经授权的执行位置。请按 missing 核对，勿猜端口、路径或凭据。可用 docs(query='deployment_inputs_required') 查约定。",
    "unknown_share": "环境未配置该共享约定，请核对约定名和角色。",
    "share_outputs_required": "提供方缺少共享约定要求的输出，不能仅凭连接地址复用。",
    "shared_role_required": "共享组合尚未就绪，请先补齐同组提供方。",
    "incompatible_share": "依赖的能力或分配方式与共享约定不一致。",
    "shared_binding_conflict": "共享目标或输出与已有绑定不一致。请核对受影响的应用，另行安排迁移。",
    "github_build_pending": "已接收，后台构建中。请稍后再次检查更新，当前运行版本未变更。",
    "github_login_required": PERSONAL_LOGIN,
    "github_login_expired": PERSONAL_LOGIN,
    "github_configuration": "请站点管理员检查 github-use 的站点绑定或个人授权配置，勿向 Agent 提供凭据。",
    "github_app_required": "当前身份未匹配到 GitHub App 授权，仓库也可能不存在。请先核对仓库地址。若地址正确，"
                           "请站点管理员在「设置 → GitHub App 绑定」补充对应个人账号或组织的授权，并核对当前身份的读取权限。" + APP_APPROVAL,
    "github_app_scope": "仓库所属账号或组织已绑定，但授权范围未覆盖此仓库。请核对仓库名，"
                        "由管理员在 GitHub 安装设置中加入该仓库。沿用旧范围的授权还需在「设置 → GitHub App 绑定」重新授权。" + APP_APPROVAL,
    "github_authorization_pending": "GitHub 授权尚未完成。请等待审批，获批后再用原参数重试。" + APP_APPROVAL,
    "github_app_disconnected": "该仓库的 GitHub App 连接已断开。请管理员在「设置 → GitHub App 绑定」重新连接原账号或组织。不要切换身份重试。",
    "github_access_denied": "GitHub 拒绝访问。请核对当前 GitHub App 或个人 GitHub 连接的仓库读取权限，下载工作流产物还需 Actions 读取权限。不要切换身份重试。",
    "github_not_authorized": "请核对当前个人 GitHub 连接的仓库权限，不要切换身份重试。",
    "github_service_authorization_required": "无人值守更新缺少 GitHub App 安装授权。" + APP_SETUP,
    "github_service_access_denied": "请核对无人值守更新的 GitHub App 安装范围及仓库读取权限。" + APP_SETUP,
    "github_service_configuration": "请站点管理员检查无人值守更新使用的 github-use 绑定与 GitHub App 配置。",
    "github_service_source_unavailable": "未找到更新来源。请管理员核对仓库、分支、产物及 GitHub App 安装范围。",
    "github_unavailable": "GitHub 暂时不可用。请稍后用原参数重试，无需更改授权。",
    "github_timeout": "GitHub 请求超时。请稍后用原参数重试，无需更改授权。",
    "github_not_found": "未找到仓库或分支。请核对仓库地址、分支和当前授权的读取范围，不要切换身份重试。",
    "github_no_matching_run": "该提交还没有成功的工作流运行。请核对分支与工作流，构建成功后再试。",
    "github_artifact_not_found": "请核对对应提交的成功工作流是否上传了同名产物，产物是否已过期。",
    "github_workflow_not_found": "未找到工作流。请核对仓库内的工作流文件名，例如 build.yml。",
    "github_artifact_unavailable": "无法下载产物，请核对工作流、产物名、有效期和 GitHub 读取权限。",
    "github_rate_limited": "GitHub 请求次数已达上限，请稍后重试。",
    "github_edit_required": "已有应用请用 options(intent=app_edit,application=应用名) 修改构建设置。",
    "project_conflict": "应用与现有登记冲突。先用 inspect(query=应用名或仓库地址) 核对来源。确认要单独登记另一 GitHub 应用时，用 application 指定不同的名称。",
    "github_source_policy_required": "请站点管理员为单独登记 GitHub 应用指定默认来源策略，无需选择 GitHub 账号。",
    "invalid_github_url": "repository 只填 https://github.com/owner/repo 形式的仓库地址，勿附加凭据、分支或文件路径。",
    "invalid_github_branch": "请填写分支名，留空时省略 branch 使用默认分支。",
    "invalid_build_options": "使用 github_actions 时须填写 workflow 文件名和 artifact 产物名。devops 请省略这两项。",
    "invalid_build_provider": "build_provider 只能选 devops 或 github_actions。",
    "chat_listener_migration_required": "原实例占用固定端口。请与管理员约定首次交接窗口，勿自动停止正在服务的实例。",
    "registry_migration_required": "请先核验并迁移原文件索引到 PostgreSQL，不能直接启动空库。",
    "rolling_unsupported": "该运行时不支持所选滚动策略，请查看候选的 runtime 和 defaults。",
    "invalid_rolling": "最大不可用数须小于目标数，与临时增量不能同时为零。请核对就绪与排空时间。",
    "scale_unsupported": "先 inspect(view=replicas,deployment=...) 核对运行时和容量。Registry 多副本需使用 PostgreSQL。",
    "incompatible_exports": "更新会改变实例现有的对外能力，请核对包与实例导出后再试。",
    "migration_review_required": "当前版本或候选缺少已核准的数据兼容证明。请管理员核对数据格式、备份和回滚方案后再发布。",
    "gateway_scope_required": "请先核对网关配置归属，未获委托的路由不能随发布修改。",
    "approval_required": "需要站点批准，不能自行确认。",
    "read_only": "当前身份只可预览，联系有相应变更权限的操作者。",
    "invalid_path": "检查来源内的清单路径，登记时可指定 manifest。",
    "binding_required": "按 dependency 与候选补充 bindings。存在多解时先询问。",
    "invalid_strategy": "请选择 auto、reuse 或 new。独立新建不能同时传已有引用。",
    "reuse_unavailable": "指定复用的服务不可用。核对环境、授权、版本与健康后重试，未自动新建。",
    "independent_unavailable": "当前绑定或模板不支持独立新建。需另选空位或先交接原有绑定。",
    "new_provider_required": "请先在独立位置发布提供方，健康后按返回的 binding 重新预览。",
    "state_selection_required": "请分别确认数据和设备身份。按 state_choices 填 state_mounts[unit][key]，复用时指定候选 ref。",
    "invalid_state_selection": "只能选择本单元已核准的数据或身份，独立新建不填 ref。",
    "state_change_requires_handoff": "已运行的部署不能直接更换数据或身份，请先备份并完成交接。",
    "state_mount_changed": "挂载来源或设备身份有变化，请核对原绑定后重新预览。",
    "state_in_use": "原数据或身份仍在使用，不能同时启动两个实例。请先完成交接。",
    "state_requires_single_instance": "该运行位置有独占的持久数据或设备身份，仅支持单实例。",
    "missing_resource": "环境中没有可用的授权供给，请先核对能力、授权或部署提供方。不要改用其他环境。",
    "dependency_in_use": "仍有使用者或未处置的分配，请先核对环境内的资源关系。",
    "allocation_review_required": "需要先核对原有分配、数据归属与提供方，不能改用空资源。",
    "binding_unavailable": "原绑定当前不可用，请核对提供方、授权和健康状态。",
    "quota_exceeded": "容量不足，请先核对环境配额和已有分配。",
    "stale_option": "候选已失效，重新查 options。",
    "stale_plan": "站点或部署已有变化，重新查询并核对后再预览。",
    "no_active_backends": "至少保留一个可接流量的副本。先恢复摘流副本或移除入口。",
    "listener_required": "站点没有唯一默认监听。请先确认是否仅发布内网，再用 route_set 选择协议和端口。",
    "transport_requires_environment": "选择线路时需在 changes 中提供 environment。只登记节点时省略 transport 和 control_port。",
    "unsupported_transport": "按 options 候选的 transports 选择 changes.transport，不要填写应用的访问协议。",
    "transport_denied": "站点不允许此连接方式，请核对候选 transports。更换方式前先确认。",
    "invalid_transport_settings": "请站点管理员核对 edge_control.transports 与 default_transport 的设置。",
    "direct_origin_required": "直连需要站点管理员先为该环境登记可信私网回源地址。不要在 changes 中传地址。",
    "direct_has_no_control_port": "直连无需隧道接入口，请移除 changes.control_port，保留应用入口端口。",
    "wireguard_pool_exhausted": "WireGuard 可用地址不足。请站点管理员核对地址池和现有线路，勿擅自删除或降级。",
    "invalid_wireguard_pool": "请站点管理员核对 edge_control.wireguard_pool 和现网网段。",
    "line_denied": "请核对公网节点与环境是否已授权、是否允许托管。外部管理的线路请由站点管理员处理。",
    "line_in_use": "请用 inspect(view=network) 核对线路上的入口。调整连接方式用 line_bind，无需先解除关联。",
    "unknown_edge": "请先用 inspect(view=network) 核对已接入节点名称。新增节点用 edge_add。",
    "invalid_port": "端口需为 1 到 65535 之间的整数。请按站点允许范围选择，勿传端口字符串。",
    "port_denied": "该端口未获准或已保留。请核对站点允许范围，不要占用 SSH 或现网端口。",
    "port_conflict": "端口与已有监听冲突，请核对节点、线路和业务监听。新建线路可省略 control_port 让站点分配。",
    "route_denied": "请核对受影响的入口和授权。缺少任一关联路由权限时请联系站点管理员。",
    "tunnel_capacity_exhausted": "站点可分配的线路端口不足。请管理员核对端口池、保留端口和在用线路。",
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
    if item.get("update_source") and result.get("revision"):
        from manager import sources
        src = site["sources"][item["source"]]
        revision = result["revision"]
        result["update_source"] = item["update_source"]
        record = src["revisions"][revision]
        proof = sources.origin(src, revision, record["digest"])
        if proof:
            result["candidate_origin"] = proof
    if item.get("readonly"):
        if item.get("consistency", {}).get("blockers"):
            return dict(result, state="blocked", code="adoption_blocked", hint=item["hint"])
        return dict(result, state="blocked", code="read_only")
    result.update(preview(db, site, grant, dict(action=action, input=inputs), registration=create))
    return supply(catalog, item["environment"], item["name"], result) if "supply_for" in result else finish(result)


def supply(catalog, environment, name, result):
    result.pop("needs_allocation", None)
    need = result.pop("supply_for", None)
    if need:
        choices = catalog.supply_options(environment, name, need,
                                         independent=result.get("code") == "new_provider_required")
        if not choices:
            result.update(next="stop", hint="当前环境没有满足全部条件的授权供给。请说明缺项或容量，"
                          "等待资源就绪，不要猜绑定或改用其他环境。")
        else:
            result.update(supply_options=choices, next="confirm_provider",
                          hint="获准的提供方需要单独部署。先确认额外资源和运行成本，获准后预览提供方，"
                               "健康后把该项的 binding 原样放到原申请 bindings[dependency]，重新预览。")
    return finish(result)


def finish(result):
    if result["state"] == "ready":
        result["next"] = ("apply" if result["approval"] == "approved" else "await_approval")
    return result


def github_placement_error(db, actor, draft, error):
    """The console and OI preview share the same GitHub placement response."""
    if "dependency_choices" not in error.details:
        raise error
    result = dict(state="blocked", code=error.code, hint=HINT.get(error.code, error.code),
                  **{k: v for k, v in error.details.items() if k in (
                      "missing", "candidates", "share", "dependency", "dependency_choices", "supply_for")})
    if "supply_for" in result:
        with db.atomic():
            site = db.site()
            return supply(Catalog(db, site, Grant(site, actor)), draft["environment"],
                          "git-" + draft.get("project", ""), result)
    return result


def apply(db, actor, args):
    check("publish", args)
    ref = args["plan_ref"]
    if ref.startswith("gw-"):
        from manager import gateways
        return gateways.apply(db, actor, args)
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
    if out.get("operation_id") and out.get("status") in ("queued", "running"):
        out.update(next="get_operation", next_input=dict(operation_id=out["operation_id"]),
                   hint="操作已受理。用原 operation_id 调 get_operation 等待至终态。每轮一次，不循环、不重复提交。")
    elif (out.get("action") == "publish" and out.get("status") == "succeeded"
          and out.get("deployment") and out.get("deployed") is not False):
        out.update(next="inspect",
                   hint="用 inspect(deployment=部署标识) 查看运行详情，核对 Release、来源和健康。")
    if out.get("kind") == "project":
        out["kind"] = "application"
    return out


# Directory entries locate a deployment. Full receipts and routes belong to the
# detail views, which remain accessible without a separate note-reading tool.
DIRECTORY_FIELDS = frozenset("""
    kind application environment deployment name display_name state health build_only
    version release_id delivery replicas running_replicas max_replicas self_managed ingress_status infrastructure
    unit_count consistency base_replicas remote_replicas running_remote_replicas runtime strategy
""".split())


def directory_entry(row):
    entry = {k: v for k, v in public_names(row).items() if k in DIRECTORY_FIELDS}
    if "consistency" in entry:
        entry["consistency"] = {k: entry["consistency"][k] for k in ("state", "blockers")
                                if k in entry["consistency"]}
    if row.get("domains"):
        entry["domains"] = row["domains"][:2]
        if len(row["domains"]) > 2:
            entry["domain_count"] = len(row["domains"])
    return entry


def observe(db, actor, action, args):
    args = args.copy()
    if action == "inspect" and args.keys() <= {"query", "limit", "cursor"}:
        page = api.call(db, actor, "discover", args)
        page["items"] = [directory_entry(r) for r in page["items"]]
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
        require(type(args["updates"]) is bool)
        require("deployment" in target, "deployment_required",
                hint="请用 inspect(query=应用名) 找 kind=deployment 行，再传 deployment 和 updates=true。")
    if args.get("updates"):
        return api.call(db, actor, "check_updates", target)
    if "project" in target:
        from manager import distribution
        app = label(target["project"])
        site = db.site()
        grant = Grant(site, actor)
        if app in distribution.applications(site, grant):
            record = db.get("project", app, False)
            if (not record or record.get("removed") or not grant.has("actions", "status")
                    or not grant.sees(target) or not grant.has("sources", record.get("source"))):
                data = distribution.directory(db, site, grant, dict(view="distribution", application=app), "inspect")
                return dict(data, kind="application", application=app, build_only=True, delivery=["registry"])
            result = public_names(api.call(db, actor, "status", dict(target=target)))
            result["delivery"] = ["download" if record.get("build_only") else "deployment", "registry"]
            return result
    return public_names(api.call(db, actor, "status", dict(target=target)))


def manager_overview(db, site, grant):
    """The managed deployment is authoritative, even without a local host binding."""
    from manager.units import cluster_snapshot
    grant.check("status", {})
    key = site.get("self_deployment_ref")
    dep = db.get("deployment", key, False) if key else None
    if not dep or not grant.sees(dep) or dep.get("state") == "removed":
        return dict(state="not_visible", next="inspect",
                    hint="当前权限内未找到自管理部署。可用 inspect(query=应用名) 查受管应用。"
                         "只有首次初始化或接管宿主才需要 view=system。")
    result = dict(state="managed", self_deployment=key, application=dep["project"],
                  environment=dep["environment"], status=dep["state"], health=dep.get("health", "unknown"),
                  release_id=dep.get("release_id"), next="inspect",
                  hint="更新前用 inspect(deployment=self_deployment 的值, updates=true) 核对候选。"
                       "用 view=replicas 和 deployment 查副本。不需要接入宿主。")
    if snapshot := cluster_snapshot(db, site, dep):
        result.update(snapshot[1])
    return result


def package_receipt(db, actor, result):
    """Offer only files in this release. Sharing remains a separate approved action."""
    from manager import builds
    rid, app = result["release_id"], result["application"]
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        if not grant.has("actions", "history"):
            return result
        files = list(builds._files(db, site, grant, app, rid))
        if not files:
            rel = db.get("release", rid, False)
            if rel and not rel.get("package") and builds._access(grant, rel, history=True):
                result.update(delivery="deployment",
                              hint="服务已构建，尚未部署。用 options(intent=reuse, release_id=本次版本, "
                                   "application=应用名, environment=目标环境) 部署同一份成品。")
            return result
        refs = {r["name"]: r["ref"] for r in
                builds._choices(db, site, grant, "distribute", app, release_id=rid)}
        items = []
        for row in files[:5]:
            item = {k: row[k] for k in ("name", "size", "sha256", "published", "public_url") if k in row}
            if row["name"] in refs:
                item["share_ref"] = refs[row["name"]]
            items.append(item)
    result.update(artifacts=items, artifact_count=len(files),
                  hint="文件已构建，无需部署。已公开文件直接使用 public_url。")
    if refs:
        result["hint"] += ("仅在用户要求公开下载时，继续用对应文件的 share_ref 调 preview(ref)，"
                           "核对名称和 release_id 后按审批结果 apply，返回 public_url。"
                           "完整候选用 options(intent=distribute, target=download, release_id=本次版本)。")
    return result


def interact(db, actor, action, args, request=None):
    require(action in TOOLS, "unknown_action")
    schema = TOOLS[action]["input_schema"]
    fields(args, " ".join(schema["required"]), " ".join(schema["properties"]))
    if action == "docs":
        with db.atomic():
            Grant(db.site(), actor).check("discover", {})
        from sdk.documentation import lookup
        return lookup(args)
    from manager import fleet, store
    if fleet.handles(action, args):
        return fleet.interact(db, actor, action, args)
    if store.handles(action, args):
        result = store.interact(db, actor, action, args)
        if result.get("status") == "failed" and result.get("code") in RUNTIME_HINTS:
            result.setdefault("hint", RUNTIME_HINTS[result["code"]])
        return result
    from manager import distribution, gateways, builds, lifecycle, registry_build
    if action == "inspect" and args.get("view") in lifecycle.VIEWS:
        return lifecycle.inspect(db, actor, args)
    if action == "options" and args.get("target") == "registry" and args.get("intent") == "rollback":
        raise Refusal("invalid_intent", hint="回退推荐请用 options(intent=withdraw, target=registry, "
                      "application=包名, release_id=当前推荐)。先用 inspect(view=releases, application=包名) 核对。")
    if action == "options" and args.get("intent") in builds.SHARE:
        require(args.get("target") in ("registry", "download"), "distribution_target_required")
    if builds.handles(action, args):
        return builds.interact(db, actor, action, args)
    if registry_build.handles(action, args):
        return registry_build.interact(db, actor, action, args)
    if distribution.handles(action, args):
        return distribution.interact(db, actor, action, args)
    if action == "options" and isinstance(args.get("intent"), str) and args["intent"] in gateways.TASKS:
        return gateways.options(db, actor, args)
    if action == "preview" and label(args["ref"]).startswith("gw-"):
        try:
            return gateways.preview(db, actor, args)
        except Refusal as error:
            if error.code == "denied":
                raise
            return dict(state="blocked", code=error.code, hint=gateways.HINT.get(error.code,
                        "请核对授权、当前关联和资源范围。"))
    if action == "inspect" and args.get("view"):
        from manager import edge_control, units, surface
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            if args["view"] == "manager":
                fields(args, "view")
                return manager_overview(db, site, grant)
            if args["view"] == "assembly":
                from manager import assembly
                return assembly.inspect(db, site, grant, args)
            if args["view"] == "replicas":
                fields(args, "view deployment")
                return units.inventory(db, site, grant, args["deployment"])
            fields(args, "view", "environment application deployment query")
            require(args["view"] == "network", "invalid_input")
            result = edge_control.inspect(db, site, grant, args)
            result["intents"] = [k for k in surface.FORM if grant.has("actions", surface._cap(k))
                                 and (k != "edge_reset" or result["can_issue_installer"])
                                 and (k in ("app_edit", "github_register", "replica") or site.get("edge_control"))]
        result.update(gateways.inventory(db, site, grant, args))
        if any(g.get("editable") for g in result["gateways"] + result["available_gateways"]):
            result["intents"].extend(gateways.TASKS)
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
                        **{k:v for k,v in error.details.items() if k in ("missing","unexpected_count","candidates")})
    if action == "preview" and (label(args["ref"]).startswith("connect-") or
                                args["ref"].split("-")[-1].startswith("git")):
        if args["ref"].startswith("connect-"):
            fields(args, "ref repository", "domain application port bindings " + " ".join(intake.BUILD_FIELDS))
        else:
            fields(args, "ref", "domain bindings")
        with db.atomic():
            site = db.site()
            grant = Grant(site, actor)
            item, verb, target, _ = Catalog(db, site, grant).select(args["ref"])
            require(verb == "publish_github", "stale_option")
        draft = {k: v for k, v in args.items() if k != "ref"}
        draft.update(target)
        if "application" in draft:
            draft["project"] = label(draft.pop("application"))
        try:
            result = public_names(intake.preview(db, actor, draft, expected_revision=item.get("revision")))
        except Refusal as error:
            if "dependency_choices" in error.details:
                return github_placement_error(db, actor, draft, error)
            if error.code not in HINT:
                raise
            return dict(state="blocked", code=error.code, hint=HINT.get(error.code, error.code),
                        **{k:v for k,v in error.details.items() if k in ("missing","candidates","share","dependency","dependency_choices")})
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
                              **{k: v for k, v in error.details.items() if k in ("missing", "unexpected_count", "dependency", "candidates")})
            if result.get("code") in HINT:
                result.setdefault("hint", HINT[result["code"]])
            return public_names(result)
    if action == "apply":
        return public_names(apply(db, actor, args))
    if action in ("history", "inspect"):
        return observe(db, actor, action, args)
    result = public_names(api.call(db, actor, action, args, request))
    if (action == "get_operation" and result.get("action") == "build" and result.get("status") == "succeeded"
            and result.get("application") and result.get("release_id")):
        return package_receipt(db, actor, result)
    return result
