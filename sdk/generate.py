"""Public OI contract. Manager commands and policy names stay internal."""
import json
from pathlib import Path

AREAS = {
    "application": ("register", "switch_source", "connect", "remove"),
    "version": ("build", "launch", "update", "reuse", "rollback"),
    "runtime": ("start", "stop", "restart", "scale", "undeploy"),
    "resource": ("launch", "update", "reuse", "undeploy"),
    "network": ("ingress",),
    "maintenance": ("policy", "backup", "restore", "prune"),
}

INTENTS = {
    "connect": "从公开 GitHub 仓库首次上线",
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
REF = dict(operation_id=string(), plan_ref=string())
TOOLS = {
    "options": action(
        "部署、发布、上线、登记来源、切换、构建、更新、重启、回滚先用此工具。按应用或来源、服务名、域名搜候选。"
        "环境指站点内的环境，不是 Host。新部署选 launch，复用成品选 reuse，结果含各版本的使用方 used_by，无需逐个查详情。唯一匹配时以返回的 ref 调 preview，多解先确认。"
        "仅登记来源没有匹配项时停止，告知需要管理员批准。不要猜位置或 ID。", **OBJECT, **PAGING,
        query=string("一个名称或关键词，可单独传"),
        area=string("不确定意图时仅传类别，查该类可用任务。资源供给见 inspect(environment)。", *AREAS),
        intent=string("登记 register，换源 switch_source，公开 GitHub 首发 connect，新部署 launch，更新 update，"
                      "复用 reuse，回滚 rollback，停机 stop，下线 undeploy。其他任务可按 area 查。")),
    "preview": action(
        "预览变更，使用 options 的 ref。通常只传 ref，省略即沿用原清单。blocked 时按提示处理。"
        "用户要求实际执行且 ready、approval=approved 时才用 apply(plan_ref, confirm=true) 提交一次，仅预览则停止。",
        "ref", ref=string("候选引用，非部署 ID"), domain=string("需要新增的域名"),
        repository=string("仅 connect，公开 GitHub HTTPS 仓库 URL"), application=string("仅 connect，可选应用名"),
        port=dict(type="integer", minimum=1, maximum=65535),
        revision=string("仅改选其他源码版本才填"), manifest=string("仅登记或明确要求更改路径时填写"),
        bindings=dict(type="object", description="仅按预检依赖提示指定"),
        replicas=dict(type="integer", minimum=1), ingress=LIST, add=LIST, update=LIST, remove=LIST,
        data=string("数据键"), backup_id=string(), destination=string("", "new", "replace"),
        changes=dict(type="object", description="维护策略变更")),
    "apply": action(
        "执行已获准的部署或变更。确认用户要求执行且预览已批准，同时传原 plan_ref 和 confirm=true，只提交一次。"
        "排队或执行中用 get_operation 查询至终态，禁止重复发布。",
        "plan_ref confirm", plan_ref=string(), confirm=dict(type="boolean", const=True)),
    "get_operation": action(
        "查询发布进度、结果。提供 operation_id 或 plan_ref 之一。仅 succeeded 且 deployed 不为 false 才算完成，"
        "公网还要检查 routes。", **REF),
    "inspect": action(
        "查询应用、环境内资源和分配、部署状态和域名。无参数列目录，传 query 搜索或从三个引用中指定一个。查部署更新可传 updates=true。"
        "要部署或更改请先用 options。", **OBJECT, query=string(), updates=dict(type="boolean"), **PAGING),
    "history": action(
        "按应用、部署、环境三选一查看有权访问的历史操作、版本、备份或事件。", **OBJECT,
        kind=string("", "operation", "release", "backup", "incident"), ref=string(), **PAGING),
    "diagnose": action("按操作或部署查询失败原因、耗时和获准的日志。",
                       **dict(operation_id=string(), deployment=string(), since=string(),
                              view=string("", "summary", "logs", "metrics"), **PAGING)),
    "healthcheck": action("执行部署的健康探针。仅查看已有状态用 inspect。",
                          "deployment", deployment=string(), incident=string()),
}


def generate():
    path = Path(__file__).resolve().parents[1] / "app" / "app.yaml"
    manifest = dict(version=1, app=dict(code="loom-devops"),
                    runtime=dict(command=["python3", "-I", "-B", "-u", "worker.py"]),
                    actions=TOOLS)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    generate()
