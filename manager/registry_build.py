"""Source builds stop at private candidate intake. Publication has its own plan."""

import hashlib
import re

from manager import distribution as dist, package_versions, registry_recipes, store_sources
from manager.state import Grant, now
from providers import github_access, github_app, github_managed
from sdk.contract import Refusal, digest, fields, label, new, require

REF = "reg-build-ref-"
PLAN = "reg-build-plan-"
OP = "reg-build-op-"
HINT = {
    "build_unavailable": "此 Registry 暂无可用的源码构建服务。可检查站点构建配方，已签收的 CI 候选仍可分发。",
    "source_unavailable": "无法解析获准仓库的最新提交。请检查软件源和仓库授权。",
    "github_app_scope": "请在设置的 GitHub App 绑定中确认站点已获准读取这个仓库，然后重新查询构建选项。",
    "github_source_too_large": "源码归档超过 64 MiB。请改用已授权的 CI 候选。",
    "build_busy": "构建节点忙，请稍后重新查询构建选项。",
    "stale_option": "源码或构建范围已变化，请重新查询构建选项并预览。",
    "invalid_candidate": "制品未通过校验，不能分发。请检查配方、平台和版本。",
    "distribution_unavailable": "无法连接 Registry 发布服务，请检查站点接入状态。",
}


def handles(action, args):
    return (
        action == "options" and args.get("intent") == "build" and args.get("target") == "registry"
        or action == "preview" and str(args.get("ref")).startswith(REF)
        or action in ("apply", "get_operation", "diagnose") and (
            str(args.get("plan_ref")).startswith(PLAN) or str(args.get("operation_id")).startswith(OP)
        )
    )


def visible(cfg, row):
    return bool(cfg and dist.identity(row) in row["packages"]
                and set(row["packages"]).issubset(cfg["packages"]) and dist.permitted(cfg, row))


def build_scope(db, actor):
    # Live subscriptions belong to the build plan's policy hash only. Keep the
    # deployment authority shared by the Manager and the supervisor unchanged.
    site = db.site()
    configs = site.get("distributions", {})
    if any("recipe_sources" in cfg or cfg.get("github_app_sources") for cfg in configs.values()):
        site = dict(site, distributions={rid: dict(cfg) for rid, cfg in configs.items()})
        grant = Grant(site, actor)
        registry_recipes.materialize(site, {
            sid: source for sid, source in store_sources.sources(db, site).items()
            if store_sources.visible(source, grant)
        })
    grant = Grant(site, actor)
    return grant, dist.scope(site, grant)


def prefix(rid, package):
    return REF + digest(rid)[:16] + digest(package)[:16]


def private_source(db, actor, url, commit=None):
    """Only the Manager can read a site binding. Never forward a token or checkout path."""
    slug = url.removeprefix("https://github.com/")
    try:
        scope = github_managed.read_scope(db, db.base_site(), actor)
        reader = github_app.reader(actor, slug, scope=scope)
        require(reader, "github_app_scope")
        if commit is None:
            head = github_access.metadata(reader, "resolve", dict(repository=slug, ref="main"))
            require(head.get("repository", "").lower() == slug.lower()
                    and re.fullmatch("[0-9a-f]{40}", head.get("commit", "")), "source_unavailable")
            return dict(source_repository=slug, source_commit=head["commit"])
        data, _ = github_access.invoke(reader, "archive", dict(repository=slug, commit=commit), limit=64 << 20)
        return dict(source_repository=slug, source_commit=commit, archive=data,
                    archive_size=len(data), archive_sha256=hashlib.sha256(data).hexdigest())
    except Refusal as exc:
        if exc.code in ("github_app_scope", "github_source_too_large"):
            raise
        if exc.code in ("github_access_denied", "github_login_required", "github_not_found"):
            raise Refusal("github_app_scope") from None
        raise Refusal("source_unavailable") from None


def options(configs, grant, args):
    fields(args, "intent target", "application package_kind registry limit cursor query area")
    require(grant.has("actions", "distribution_read"), "denied")
    require(args.get("package_kind", "app") in ("app", "bundle")
            and isinstance(args.get("query", ""), str))
    if "registry" in args:
        rid = label(args["registry"])
        require(rid in configs, "denied")
        configs = {rid: configs[rid]}
    app = label(args["application"]) if "application" in args else None
    rows, errors = [], []
    for rid, cfg in configs.items():
        packages = [pkg for pkg in cfg["packages"]
                    if pkg.partition("/")[2] == app
                    and ("package_kind" not in args or pkg.startswith(args["package_kind"] + "/"))
                    and registry_recipes.subscribed(cfg, pkg)] if app else []
        if app and not packages:
            continue
        bound = cfg.get("github_app_sources", {})
        try:
            # Options are retryable across replicas. No network checkout,
            # GitHub App request or publisher-side plan is allowed here.
            result = dist.remote(cfg, "build_catalog")
        except Refusal as exc:
            # A CI-only publisher may not provide the build protocol.
            code = "build_unavailable" if exc.code == "invalid_candidate" else exc.code
            errors.append(dict(registry=rid, code=code))
            continue
        if result.get("code"):
            errors.append(dict(registry=rid, code=result["code"]))
        for offer in result["items"]:
            item = dict(offer, registry=rid, target="registry", intent="build")
            if not all(registry_recipes.subscribed(cfg, pkg, item["repository"]) for pkg in item["packages"]):
                continue
            if not dist.matches(args, item) or not visible(cfg, item):
                continue
            source = bound.get(dist.identity(item))
            if bool(source) != bool(item.get("github_app")) or source and source != item["repository"]:
                continue
            if app:
                require(item["platforms"], "invalid_candidate")
                item["ref"] = prefix(rid, dist.identity(item)) + digest([grant.actor, cfg, item])
            rows.append(item)
    hint = ("用 preview(ref) 读取并固定主线提交、版本和目标平台。构建只生成候选，之后再预览分发。" if app else
            "用 options(intent=build,target=registry,application=包名,package_kind=类型) 选择配方，再预览提交。")
    if not rows:
        hint = (HINT.get(errors[0]["code"]) if errors else None) or (
            "没有匹配的构建配方。请核对软件源、包名及范围，或用 inspect(view=distribution) 查看现有候选。")
    return dist.page(rows, args, errors=errors, next="preview" if app and rows else "options" if rows else "inspect",
                     hint=hint)


def pin_recipe(db, cfg, grant, offer):
    recipe = {k: v for k, v in offer.items() if k not in ("registry", "intent", "target", "ref")}
    try:
        pin = private_source(db, grant.actor, recipe["repository"]) if recipe.get("github_app") else {}
        result = dist.remote(cfg, "build_options", application=recipe["application"],
                             package_kind=recipe["kind"], **pin)
        if result.get("code"):
            raise Refusal(result["code"])
    except Refusal as exc:
        raise Refusal(exc.code, hint=HINT.get(exc.code, HINT["build_unavailable"])) from None
    require(len(result["items"]) == 1, "stale_option", hint=HINT["stale_option"])
    selected, = result["items"]
    require(all(selected.get(k) == value for k, value in recipe.items())
            and (not pin or selected.get("commit") == pin["source_commit"]),
            "stale_option", hint=HINT["stale_option"])
    require(re.fullmatch("[0-9a-f]{64}", selected["key"])
            and re.fullmatch("[0-9a-f]{40}", selected["commit"]) and selected["version"], "invalid_candidate")
    return dict(offer, commit=selected["commit"], version=selected["version"]), selected["key"]


def preview(db, configs, grant, args):
    fields(args, "ref")
    ref = label(args["ref"])
    for rid, cfg in configs.items():
        for package in cfg["packages"]:
            if ref.startswith(prefix(rid, package)):
                kind, app = package.split("/", 1)
                query = dict(intent="build", target="registry", registry=rid, package_kind=kind, application=app)
                result = options({rid: cfg}, grant, query)
                offers = [item for item in result["items"] if item["ref"] == ref]
                require(len(offers) == 1, "stale_option", hint=HINT["stale_option"])
                item, key = pin_recipe(db, cfg, grant, offers[0])
                plan = dict(actor=grant.actor, policy=digest(cfg), summary=item, key=key,
                            operation_id=new("reg-build-op"), plan_ref=new("reg-build-plan"), expires=now()+300000)
                with db.atomic():
                    db.put("registry_build_plan", plan["plan_ref"], plan)
                approved = dist.allowed(grant)
                return dict(item, state="ready", plan_ref=plan["plan_ref"], expires_in_seconds=300,
                            approval="approved" if approved else "required", next="apply" if approved else "await_approval",
                            hint="仅从固定提交构建到候选区，不发布、不更新设备。" if approved else
                                 "此身份需要分发权限和审批才能构建候选。")
    raise Refusal("stale_option", hint=HINT["stale_option"])


def verify(row, items):
    seen = set()
    for item in items:
        key = dist.identity(item), item["platform"]
        require(key not in seen and key[0] in row["packages"] and key[1] in row["platforms"]
                and item["version"] == row["version"] and re.fullmatch("[0-9a-f]{64}", item["sha256"]),
                "receipt_mismatch")
        seen.add(key)
    require({i["platform"] for i in items if dist.identity(i) == dist.identity(row)}
            == set(row["platforms"]), "receipt_mismatch")


def distribution_options(row, items):
    """Member candidates must be distributed before a newly built Bundle."""
    entries = sorted({(i["kind"], i["application"]) for i in items})
    return [
        dict(intent="distribute", target="registry", registry=row["registry"],
             application=app, package_kind=kind,
             release_id=package_versions.release_id(row["registry"], dict(row, application=app, kind=kind)))
        for kind, app in entries
    ]


def request_build(db, actor, cfg, plan, writing, retry):
    job = dict(operation_id=plan["operation_id"], key=plan["key"])
    if not writing or retry:
        # A lost acknowledgement must not cause a second download or turn
        # accepted work into a failure after the binding has changed.
        try:
            return dist.remote(cfg, "build_status", **job)
        except Refusal as exc:
            if not writing or exc.code != "not_accepted":
                raise
    item = plan["summary"]
    if item.get("github_app"):
        job.update(private_source(db, actor, item["repository"], item["commit"]))
    return dist.remote(cfg, "build_submit", **job)


def command(db, actor, action, args):
    writing = action == "apply"
    if writing:
        fields(args, "plan_ref confirm")
        require(args["confirm"] is True, "confirmation_required")
    else:
        fields(args, "", "plan_ref operation_id")
        require(len(args) == 1, "bad_reference")
    with db.atomic():
        grant, configs = build_scope(db, actor)
        if "plan_ref" in args:
            ref = label(args["plan_ref"])
        else:
            ref = db.get("registry_build_operation", label(args["operation_id"]))["plan_ref"]
        plan = db.get("registry_build_plan", ref)
        item = plan["summary"]
        cfg = configs.get(item["registry"])
        require(visible(cfg, item), "denied")
        if writing:
            require(plan["actor"] == actor and dist.allowed(grant), "denied")
        oid = plan["operation_id"]
        row = db.get("registry_build_operation", oid, False)
        retry = bool(row and writing and item.get("github_app"))
        if row and row["status"] in dist.TERMINAL:
            return row
        require(digest(cfg) == plan["policy"], "stale_plan")
        if not row:
            require(writing, "not_accepted")
            require(plan["expires"] >= now(), "plan_expired")
            row = dict(item, operation_id=oid, action="build", plan_ref=ref, created=now(), status="queued", items=[])
            db.put("registry_build_operation", oid, row)
    try:
        result = request_build(db, actor, cfg, plan, writing, retry)
    except Refusal as exc:
        # A transport failure does not prove the job failed. Keep the ID queryable.
        if exc.code not in {"build_unavailable", "source_unavailable", "stale_option", "build_busy",
                            "invalid_candidate", "github_app_scope", "github_source_too_large"}:
            raise
        result = dict(status="failed", code=exc.code)
    with db.atomic():
        row = db.get("registry_build_operation", oid)
        if row["status"] in dist.TERMINAL:
            return row
        status = result["status"]
        require(status in dist.TERMINAL | {"queued", "running"}, "receipt_mismatch")
        if status == "succeeded":
            items = result.get("items", [])
            verify(row, items)
            row.update(items=items, next="options", distribution_options=distribution_options(row, items),
                       hint="已签收候选，尚未上架。若要求发布，按顺序将 distribution_options 各项原样传给 options，"
                            "核对摘要，分别预览并确认。关联 Bundle 在分发成员时自动重组，无需另建。")
        elif status == "failed":
            code = result.get("code", "build_failed")
            row.update(code=code, next="inspect", hint=HINT.get(code, "构建未完成，请核对构建服务与源码。"))
        else:
            row.update(next="get_operation", hint="按 operation_id 跟进构建，不要重复提交。")
        if status in dist.TERMINAL:
            row["finished"] = now()
        row["status"] = status
        db.put("registry_build_operation", oid, row)
        return row


def interact(db, actor, action, args):
    if action in ("preview", "apply"):
        require(db.get("migration", package_versions.MIGRATION, False), "migration_in_progress")
    if action in ("apply", "get_operation", "diagnose"):
        return command(db, actor, action, args)
    grant, configs = build_scope(db, actor)
    if action == "preview":
        return preview(db, configs, grant, args)
    return options(configs, grant, args)
