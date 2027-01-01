"""Public OI contract. Manager commands and policy names stay internal."""
import json
from pathlib import Path

AREAS = {
    "application": ("github_register", "app_edit", "register", "switch_source", "connect", "remove"),
    "version": ("build", "launch", "update", "reuse", "rollback"),
    "distribution": ("distribute", "withdraw"),
    "runtime": ("replica", "start", "stop", "restart", "scale", "undeploy"),
    "resource": ("launch", "update", "reuse", "undeploy"),
    "network": ("gateway_attach", "gateway_adopt", "gateway_release", "gateway_detach",
                "edge_add", "line_bind", "zone_add", "record_set", "route_set", "route_remove",
                "edge_reset", "line_unbind", "edge_remove", "record_remove", "zone_remove", "ingress"),
    "maintenance": ("policy", "backup", "restore", "prune"),
}

INTENTS = {
    "withdraw": "撤销公开下载或回退 Registry 推荐",
    "distribute": "分发指定文件到下载中心或包到 Registry",
    "gateway_attach": "关联已有 edge-use，可选择范围",
    "gateway_adopt": "接管已关联网关的指定配置",
    "gateway_release": "归还配置，保留现有业务",
    "gateway_detach": "解除网关关联并归还配置",
    "edge_reset": "撤销公网节点身份，等待重新接入", "line_unbind": "解除未使用的环境线路",
    "edge_remove": "移除未绑定、无引用的公网节点", "record_remove": "移除未使用的外部解析关联",
    "zone_remove": "移除空的根域名",
    "edge_add": "接入公网节点，可同时绑定环境",
    "zone_add": "登记根域名和默认解析", "record_set": "设置精确或泛域名解析",
    "line_bind": "关联公网节点与环境或切换回源线路", "route_set": "配置应用域名或 IP 路由",
    "route_remove": "移除应用入口", "replica": "摘流、恢复或重启副本",
    "app_edit": "编辑应用信息或 GitHub 构建设置", "github_register": "登记 GitHub 应用，暂不发布",
    "connect": "从 GitHub 仓库首次上线",
    "register": "登记来源，不上线", "switch_source": "变更默认来源，保留现有部署",
    "build": "仅构建", "launch": "在空位部署新实例", "update": "构建并更新已有部署",
    "reuse": "部署已有制品，不构建", "rollback": "回滚本部署的历史版本",
    "start": "启动", "stop": "停止", "restart": "重启", "scale": "调整副本",
    "ingress": "修改服务入口", "policy": "修改维护策略", "backup": "备份",
    "restore": "恢复数据", "prune": "清理无引用版本", "undeploy": "下线", "remove": "移除登记",
}


def string(description="", *choices):
    obj = dict(type="string", minLength=1)
    if description:
        obj["description"] = description
    if choices:
        obj["enum"] = list(choices)
    return obj


def action(description, required="", **properties):
    return dict(description=description, input_schema=dict(
        type="object", required=required.split(), properties=properties,
        additionalProperties=False))


PAGING = dict(limit=dict(type="integer", minimum=1, maximum=50), cursor=string("上页的 cursor"))
OBJECT = dict(application=string("应用名"), environment=string("环境名"), deployment=string("部署引用"))
LIST = dict(type="array", items={"type": "object"}, minItems=1, maxItems=64)
PACKAGE = dict(registry=string("分发仓库 ID，查所有授权仓库可省略"),
               package_kind=string("Registry 构建、分发时的类型，OIApp 选 app，Bundle 选 bundle","app","bundle"))
REF = dict(operation_id=string(), plan_ref=string())
def state_mounts():
    return dict(type="object", description="按 state_choices 的单元和逻辑名称分别选择持久卷、设备身份。只传策略和候选 ref，不传路径或凭据。",
                additionalProperties=dict(type="object", additionalProperties=dict(
                    type="object", additionalProperties=False, required=["strategy"],
                    properties=dict(strategy=string("沿用、复用已有或独立新建", "auto", "reuse", "new"),
                                    ref=string("复用状态的候选引用")))))


TOOLS = {
    "docs": action(
        "只读 DevOps 开发规范。开发应用用 docs(doc='guide') 查 deployment.yaml、依赖绑定和来源发布规则。"
        "按项目说明写最小清单，用 preview 验证。遇到具体缺项再检索，无需预读其他示例。查现场用 inspect，查候选用 options。",
        query={**string("用文档中的字段名、术语或错误码。空格表示同节全部出现，勿拼入项目自定义值"), "maxLength": 100},
        doc=string("构建、复用、分发和推荐回退填 delivery。主机接入和扩容填 hosts。接入软件源、安装套件填 store，节点配置填 nodes，开发应用填 guide。需要浏览目录时空参调用。与 query 同用时仅搜索本篇"),
        section=string("与 doc 一起按目录或搜索结果中的章节原名直接阅读，读到节尾停止"),
        before={"type": "integer", "minimum": 0, "maximum": 1000, "description": "搜索命中处向前展示的字数"},
        after={"type": "integer", "minimum": 0, "maximum": 1000, "description": "搜索命中处向后展示的字数"},
        limit={"type": "integer", "minimum": 1, "maximum": 10, "description": "每页搜索结果条数"},
        cursor=string("续页时保持原参数，传回上一页的 cursor"),
        offset={"type": "integer", "minimum": 0, "description": "仅连续阅读，起始字符位置，从 0 计"},
        length={"type": "integer", "minimum": 1, "maximum": 4000, "description": "仅连续阅读，本次最多字数，按 next_offset 或 cursor 续读"}),
    "options": action(
        "先 inspect(view=hosts)。接入用 intent=host_join，可带 environment。已有机器加 query=主机 host，选 connections 中 can_adopt=true 的连接，预览传 changes.source=ois 与 changes.oi_host=连接的 host。机器就绪后指定应用扩容用 host_scale，加 node=主机标识、deployment=部署标识。"
        "商店应用、工具包或容器与 OIApp 混合套件用 intent=install，item 填 inspect(view=store) 的 key，"
        "environment 选环境，工具包可用 node 选机器。预览会核对依赖和可复用服务。订阅软件源用 store_add，管理用 store_sync/store_enable/store_disable/store_remove 和 source_id。"
        "已构建服务上线用 intent=reuse 并传 release_id，避免重新构建。构建安装包或下载文件用 intent=build, target=download。名称不确定时用 query 搜索，application 只填目录中的准确标识。"
        "文件默认私有。用户要求发布下载时用 distribute，撤销用 withdraw，均传 target=download 和本次 release_id。"
        "编写部署清单或查询依赖约定用 docs(doc='guide')。"
        "已有环境自定义组合可 inspect(view=assembly)。接管已有 DevOps 或初始化新系统用 area=system。"
        "从源码更新 OIApp 或 Bundle 用 intent=build,target=registry,application=包名，省略包名查配方。构建完成只生成候选。"
        "发布到 Registry 用 intent=distribute, target=registry 和 application 包名，自动重组受影响的 Bundle，不安装设备。回退推荐用 intent=withdraw, target=registry，传 inspect(view=releases) 中推荐版的 release_id。"
        "应用、发布、域名、公网节点和线路变更先用此工具。按应用或来源、服务名、域名搜候选。"
        "新 GitHub 仓库先用 inspect(query=仓库地址) 查重。仅登记选 github_register，同时首发选 connect。仓库地址传给 preview，省略 options 的 query。"
        "环境指站点内的环境，不是 Host。新部署选 launch，构建后部署同一份成品选 reuse 并传 release_id，结果含各版本的使用方 used_by，无需逐个查详情。唯一匹配时以返回的 ref 调 preview，多解先确认。"
        "仅登记来源没有匹配项时停止，告知需要管理员批准。不要猜位置或 ID。", **OBJECT, **PAGING, **PACKAGE,
        target=string("构建或分发 OIApp 与 Bundle 选 registry，文件选 download，服务构建省略", "download", "registry"),
        release_id=string("指定复用、回滚、分发或要回退的当前推荐版本"),
        query=string("应用、环境、来源、部署或域名的名称片段。要做的动作填 intent"),
        area=string("首次接管或初始化 DevOps 用 system。资源供给见 inspect(environment)。", *AREAS, "system", "store"),
        item=string("商店条目完整 key，如 loom/docker-host"), node=string("安装目标节点标识"),
        source_id=string("订阅的软件源标识"),
        intent=string("主机接入 host_join，创建空环境 host_environment，加入/移出环境 host_link/host_unlink，维护/恢复 host_maintenance/host_resume，移除 host_remove，跨机扩容 host_scale。已有 edge-use 用 gateway_attach，追加接管 gateway_adopt，归还 gateway_release，解除关联 gateway_detach。新建公网节点 edge_add，关联环境或切换线路 line_bind（WireGuard、FRP TCP、FRP WebSocket、直连），根域名 zone_add，解析 record_set，公网路由 route_set。GitHub 仅登记 github_register，修改构建方式 app_edit，授权来源登记 register，换源 switch_source，GitHub 首发 connect，新部署 launch，更新 update，"
                      "复用 reuse，回滚 rollback，扩容缩容 scale，单副本操作 replica，重启 restart，停机 stop，下线 undeploy。其他任务可按 area 查。")),
    "preview": action(
        "预览变更，使用 options 的 ref。通常只传 ref，省略即沿用原清单。blocked 时按提示处理。"
        "商店按 steps 的 id 补 changes.selections 和 changes.inputs 后重新预览。核对部署、复用、Registry 上架和 OIC 安装范围。"
        "GitHub 仓库按地址自动匹配当前身份可用的个人或组织 GitHub App 授权，无需选择账号或查询仓库列表。勿传令牌、安装编号或设备码。"
        "用户要求实际执行且 ready、approval=approved 时才用 apply(plan_ref, confirm=true) 提交一次，仅预览则停止。",
        "ref", ref=string("候选引用，非部署 ID"), domain=string("需要新增的域名"),
        repository=string("仅 connect，填 https://github.com/owner/repo。github_register 用 changes.repository"),
        application=string("仅 connect。多应用仓库按 candidates 中的 application 选择，单应用省略。"),
        branch=string("connect 用分支名，默认 HEAD"),
        build_provider=string("connect 默认 devops。github_actions 取固定提交已成功的工作流产物",
                              "devops", "github_actions"),
        workflow=string("connect 使用 github_actions 时必填工作流文件名，如 build.yml"),
        artifact=string("connect 使用 github_actions 时必填准确产物名"),
        port=dict(type="integer", minimum=1, maximum=65535, description="仅 github_port_required 时补充。"),
        revision=string("仅改选其他源码版本才填"), manifest=string("仅登记或明确要求更改路径时填写"),
        bindings=dict(type="object", description="按 dependency_choices 中的 dependency 逐项指定。省略自动装配，reuse 复用候选，new 独立新建。若有 supply_options，先确认并发布提供方，健康后按 binding 重新预览。",
                      additionalProperties=dict(type="object", additionalProperties=False,
                          properties=dict(strategy=string("默认自动", "auto", "reuse", "new"),
                                          mode=string("候选绑定方式", "host", "dedicated", "shared", "external"),
                                          ref=string("复用时指定候选引用")))),
        state_mounts=state_mounts(),
        rolling=dict(type="object", description="仅 scale 候选支持时可选。省略沿用策略，按候选 defaults 调整。",
                     properties={name: dict(type="integer",minimum=int(name == "drain_timeout")) for name in
                                 ("max_unavailable","max_surge","min_ready_seconds","drain_timeout")},
                     additionalProperties=False),
        replicas=dict(type="integer", minimum=1, description="scale 使用 preview(ref,replicas=目标总数)，不要传 changes"), ingress=LIST, add=LIST, update=LIST, remove=LIST,
        data=string("数据键"), backup_id=string(), destination=string("", "new", "replace"),
        changes=dict(
            type="object", additionalProperties=True,
            description="host_join 可传 name、capabilities 数组（默认 docker）、source（script/ois/offline）、oi_host；host_scale 用 changes.replicas 指定总数。"
                        "商店软件源添加传 url，可选 revision 为分支或完整提交。安装默认复用，明确要求升级或修复时传 mode=update 或 repair。仅套件且明确同意跳过缺项才传 allow_partial=true。"
                        "仅候选注明 parameter=changes 或维护策略时填写。github_register 只需填 repository，GitHub 应用的 app_edit 沿用已登记的仓库地址。按候选选填 branch、build_provider、workflow、artifact。"
                        "gateway_attach 传 resources 数组，空数组只关联。gateway_adopt 和 gateway_release 只选候选列出的资源键，gateway_detach 传空对象。edge_add 关联环境、line_bind 建立或切换线路时，transport 按候选选择，省略则沿用已有方式或站点默认。",
            properties=dict(
                placement=dict(type="object", description="仅商店安装，按服务条目 ID 独立指定策略。默认自动，复用按 placement.candidates 选，独立新建不得指定旧实例。",
                               additionalProperties=dict(type="object", required=["strategy"], additionalProperties=False,
                                  properties=dict(strategy=string("安装策略", "auto", "reuse", "new"),
                                                  ref=string("复用目标的候选引用"), state_mounts=state_mounts()))),
                selections=dict(type="object", description="商店安装按步骤 id 选择该步骤 candidates 中的 ref。",
                                additionalProperties=dict(type="string", minLength=1, maxLength=127)),
                inputs=dict(type="object", description='商店安装按步骤 id 和 inputs 中的 key 填非敏感标识，如 {"notify":{"agent_id":"runner-1"}}。勿传凭据。',
                            additionalProperties=dict(type="object", additionalProperties=dict(
                                type="string", minLength=1, maxLength=96, pattern="^[A-Za-z0-9][A-Za-z0-9._-]*$")))))),
    "apply": action(
        "主机接入若有 command，按 hint 原样交给用户在目标设备执行，然后结束本轮。带 follow_up 的操作会自动唤醒原会话，勿等待或反复轮询。"
        "执行已获准的部署或变更。确认用户要求执行且预览已批准，同时传原 plan_ref 和 confirm=true，只提交一次。"
        "其余操作排队或执行中按原操作号调用 get_operation 等待至终态。等待期间不重复提交，不要求用户追问。",
        "plan_ref confirm", plan_ref=string(), confirm=dict(type="boolean", const=True)),
    "get_operation": action(
        "仅传 operation_id 或 plan_ref 之一。已有 follow_up 的任务等待自动续接。其余查询超时时用原号重查，勿追加参数。仍 queued/running 时继续用原号等待，"
        "每轮只调用一次，不写轮询循环、不重提。失败看 code。构建成功看制品，用户要求公开才继续分享本次文件；"
        "部署成功还需确认 deployed 不为 false 和运行状态。商店混合安装分步核对 registry 和 oiapp，确认安装、绑定及 OIS 验证结果，列出跳过项。", **REF),
    "inspect": action(
        "查主机用 view=hosts，items 按实际主机归并，instances 含已有部署。传 query=主机 host 精确查详情及 connections 中的 OIC 连接。managed=false 只读，confirmed=false 归属待核实。"
        "找应用商店、软件源、机器工具包、全家桶或套件用 view=store，可传 query，选择后 options(intent=install,item=key,environment=环境)。每页至多 50 条。"
        "用 view=releases 查版本与使用方，artifacts 查摘要和存储，dependencies 查套件成员及依赖，deliveries 查文件分发历史。用 view=builds 查构建节点、目标、任务、日志与私有文件，view=downloads 查公开下载链接，均可按 application 筛选。"
        "查看或更新 DevOps 自身用 view=manager，按 self_deployment 查版本和副本。日常构建、更新不依赖宿主接入。"
        "仅首次接管或初始化宿主查 view=system。view=inventory 仅查宿主的未接管对象和来源。"
        "已配置环境组合可传 view=assembly，可选 environment。依次对 ready 项 preview(ref)、apply、get_operation，操作成功后重新查询。应用查重传 query=GitHub 仓库完整网址或应用名，省略 view。"
        "分发仓库和软件包用 view=distribution，可加 application 查已上架版本、候选及关联 Bundle。"
        "查询应用、环境内资源和分配、部署状态和域名。无参数列目录，传 query 搜索。查单项时仅传 application、environment 或 deployment 之一，省略 view。更新前用 deployment 和 updates=true 核对真实来源与当前、候选版本。仅 available 通过 options(intent=update,deployment) 取新引用并用 candidate 作为 revision 预览。unavailable 或 diverged 时先核实。"
        "用 view=network 查网关、配置归属、域名、线路和路由。gateways 是已关联实例，available_gateways 是候选，主备线路看 lines。关联状态不证明流量可达，可按 environment、application 或 deployment 筛选关联项。副本用 view=replicas 加 deployment。", view=string("", "network", "replicas","distribution","manager","system","inventory","assembly","store","builds","downloads","hosts","artifacts","releases","dependencies","deliveries"),
        target=string("交付方式","download","registry","deployment"), release_id=string("按版本追溯"), artifact_id=string("按制品追溯"),
        include_devices=dict(type="boolean", description="主机列表和详情默认发现 OIC 连接，false 仅读取本地记录"), **PACKAGE, **OBJECT, query=string(), updates=dict(type="boolean"), **PAGING),
    "history": action(
        "按应用、部署、环境三选一查看有权访问的历史操作、版本、备份或事件。商店安装历史用 view=store。分发历史用 view=distribution。宿主操作用 view=system。", view=string("","distribution","system","store"), **PACKAGE, **OBJECT,
        kind=string("", "operation", "release", "backup", "incident"), ref=string(), **PAGING),
    "diagnose": action("用 operation_id 或 deployment 查失败原因、耗时和日志。查路由连接与日志传 view=traffic 和 route，副本日志传 view=replica_logs、deployment 和 replica。",
                       **dict(operation_id=string(), deployment=string(), since=string("起始时间，Unix 毫秒的十进制字符串"),
                              route=string("traffic 对应的 route"), replica=string(), view=string("", "summary", "logs", "metrics", "traffic", "replica_logs"), **PAGING)),
    "healthcheck": action("需要实时检查时，每个部署提交一次。记录各自的 operation_id，按原号用 get_operation 查结果。"
                          "同一检查未完成时复用原操作。仅查看已有状态用 inspect。",
                          "deployment", deployment=string(), incident=string()),
}


def generate():
    path = Path(__file__).resolve().parents[1] / "app" / "app.yaml"
    manifest = dict(version=1, app=dict(code="loom-devops"),
                    docs=dict(action="docs", title="DevOps 构建、部署与发布",
                              description="用 doc=guide 查部署约定，用 query 搜共享依赖、Registry、OIApp 和 Bundle 发布。仅提供参考文档。",
                              keywords=["DevOps", "deployment.yaml", "共享依赖", "上架", "Registry", "构建发布"]),
                    runtime=dict(command=["python3", "-I", "-B", "-u", "worker.py"]),
                    actions=TOOLS)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    generate()
