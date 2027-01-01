"""Shared App Center interface for the console and OI. No remote I/O under a DB writer lock."""
from sdk.contract import Refusal, digest, fields, label, new, require
from manager.state import Grant, now, page
from manager import store_sources as repos

ACTIONS = repos.SOURCE_ACTIONS + ("install",)
TTL = 15 * 60 * 1000
HINT = {
    "invalid_recipe": "请核对软件源声明的 recipes.json 和固定提交。",
    "native_operator_required": "请由本机管理台确认软件源中的本机构建配方。",
    "recipe_source_mismatch": "配方与应用目录中的仓库或清单不匹配，请核对软件源。",
    "recipe_driver_unavailable": "当前执行器不支持该配方，请核对构建方式和部署单元。",
    "invalid_runtime": "请核对运行工具的发布版本、目标平台和文件摘要。",
    "catalog_identity_conflict": "名称空间与来源不匹配。请检查地址，第三方软件源不能声明官方身份。",
    "catalog_already_subscribed": "已订阅此仓库。请在软件源管理中同步或启用。",
    "catalog_file_required": "仓库根目录需要 catalog.json，文件最大 1 MiB。",
    "invalid_install_mode": "仅套件支持 allow_partial。普通安装省略 changes，升级或修复用 mode=update 或 repair。",
    "unknown_catalog": "来源不存在或已移除。请重新选择软件源。",
    "stale_option": "目录或目标已变更，请重新获取候选并预览。",
    "store_target_busy": "这个环境已有安装任务，先查原操作。",
    "invalid_catalog": "目录格式不符合规范，保留上一次有效快照。",
}


def handles(action, args):
    if action == "options":
        return args.get("intent") in ACTIONS or args.get("area") == "store"
    if action in ("inspect", "history"):
        return args.get("view") == "store"
    key = {"preview": "ref", "apply": "plan_ref", "get_operation": "operation_id",
           "diagnose": "operation_id"}.get(action)
    return bool(key and str(args.get(key) or args.get("plan_ref") or "").startswith("store-"))


def _items(src):
    return {i["id"]: dict(i, key=src["id"] + "/" + i["id"], source_id=src["id"],
                          official=src["official"]) for i in src["items"]}


def _install_order(row):
    # Surface complete install paths before their individual components.
    # A stable sort retains source order within each kind, including on paging.
    return {"suite": 0, "toolkit": 1}.get(row.get("kind"), 2)


def _rows(db, actor):
    site = db.site()
    grant = Grant(site, actor)
    grant.check("discover", {})
    # Include tombstones in an administrator's identity check, never in the displayed catalog.
    sources = {sid: src for sid, src in repos.sources(db, site).items()
               if repos.visible(src, grant) or src.get("removed") and repos.administrative(grant)}
    return grant, sources, sorted(e for e, env in site["environments"].items()
                                  if grant.has("environments", e) and not env.get("offline")
                                  and not env.get("taken_over"))


def _standard_oi(db, site, grant, environment, entries, deployments, links):
    """Show registration evidence only. Preview owns readiness and service selection."""
    from manager.store_reuse import matches
    overview = dict(environment=environment, components=[], included=[
        dict(id="workspace", name="工作区", description="在本机专用目录使用文件、Shell 和技能。"),
        dict(id="code-mode", name="Code Mode", description="用程序组合调用已授权的操作。"),
        dict(id="executor", name="DevOps 执行器", description="执行管理器分配的构建和部署任务。"),
        dict(id="loom-devops", name="DevOps OIApp", description="供 Agent 查询、预览、提交和跟踪任务。"),
    ])
    for role, item, kind in (("agent_item", "loom/ra", "app"), ("suite_item", "loom/loom-full", "suite")):
        if entries.get(item, {}).get("kind") == kind:
            overview[role] = item
    bindings = site["environments"][environment].get("store_bindings", {})
    linked = {row["official"] for row in links if row["environment"] == environment}
    projects = db.all("project")
    records = {}
    for dep in deployments:
        if dep["environment"] != environment:
            continue
        project = projects.get(dep["project"], {})
        key = project.get("source")
        src = site.get("sources", {}).get(key)
        if (src and not project.get("removed") and src.get("project") == dep["project"]
                and grant.has("sources", key)):
            running = (dep["state"] == "running" and dep.get("health") in (None, "healthy")
                       and not dep.get("handed_off") and not dep.get("taken_over"))
            records[key] = records.get(key, True) and running

    # Bound sources take priority. Avoid inferring a third-party source just
    # because it happens to describe the same image as an installed service.
    apps = {key: e for key, e in entries.items() if e["kind"] == "app"}
    official = [e for e in apps.values() if e["official"]]
    observed = {}
    for key, running in records.items():
        src = site["sources"][key]
        manifest = projects[src["project"]].get("manifest")
        pinned = src.get("store_key")
        candidates = [apps[pinned]] if pinned in apps else official
        for entry in candidates:
            item = entry["key"]
            if item not in bindings and matches(src, entry, manifest):
                observed[item] = observed.get(item, True) and running
    for item, entry in apps.items():
        binding = bindings.get(item)
        running = records.get(binding) if binding else observed.get(item)
        if running is not None:
            state = "running" if running else "review"
        elif not binding and entry["official"] and entry["id"] in linked:
            state = "linked"
        elif item in ("loom/devops", overview.get("agent_item")) or binding and grant.has("sources", binding):
            state = "unknown"
        else:
            continue
        overview["components"].append(dict(item=item, name=entry["name"], state=state))
    return overview


def _recommend(db, grant, environments, *, entries=None, target=None):
    """Rank visible runtime evidence, never infer a host from an environment's spelling."""
    from manager.catalog import link_choices
    site = db.site()
    links = link_choices(site, grant)
    visible = [d for d in db.all("deployment").values() if d["state"] != "removed" and grant.sees(d)]
    running = [d for d in visible if d["state"] == "running"
               and d.get("deployment") != site.get("self_deployment_ref")]
    scores, hints = {}, {}
    pools = (db.get("catalog", "github", False) or {}).get("environments", {})
    for name in environments:
        env = site["environments"][name]
        count = sum(d["environment"] == name for d in running)
        observed = sum(d["environment"] == name for d in links)
        destinations = any(grant.has("projects", slot.get("project")) and not slot.get("adopt_only")
                           and slot.get("project") and not slot.get("self_managed")
                           for slot in env.get("slots", {}).values())
        host = pools.get(name, {}).get("host", name)
        pool = host in site.get("github", {}) and (grant.local or host in grant.data.get("github_hosts", []))
        nodes = any(grant.has("store_nodes", n) for n in env.get("store_nodes", {}))
        hints[name] = (f"运行中 {count} 个部署，已关联 {observed} 个服务" if count or observed
                       else "已暂停新部署" if pools.get(name, {}).get("paused")
                       else "可按需分配运行位置" if pool or env.get("store_runtime")
                       else "已接入工具节点" if nodes else "仅限已有运行位置" if destinations
                       else "没有可用的应用运行位置")
        scores[name] = (bool(count or observed), count + observed, bool(pool or env.get("store_runtime")),
                        nodes, destinations)
    recommended = max(scores, key=scores.get) if scores else None
    result = dict(recommended_environment=recommended, environment_hints=hints)
    seed = site.get("standard_oi")
    if (entries and any(e["official"] for e in entries.values())
            and isinstance(seed, dict) and seed.get("version") == 1
            and seed.get("environment") in environments and (not target or seed["environment"] == target)):
        result["standard_oi"] = _standard_oi(db, site, grant, seed["environment"], entries, visible, links)
    return result


def search(db, actor, args):
    from manager import store_install
    fields(args, "view", "environment query limit cursor")
    env = args.get("environment")
    with db.atomic():
        grant, sources, envs = _rows(db, actor)
        if env:
            require(env in envs, "denied")
        grant.check("status", {})
        installed = {}
        for r in db.all("store_installation").values():
            if r["environment"] in envs and (not env or r["environment"] == env):
                installed.setdefault(r["key"], []).append(r)
        items, entries = [], {}
        q = args.get("query", "")
        require(isinstance(q, str), "invalid_query")
        for src in sorted(sources.values(), key=lambda s: (not s["official"], s["id"])):
            if not src["enabled"] or src.get("removed"):
                continue
            for item in _items(src).values():
                entries[item["key"]] = item
                if _matches(item, q):
                    items.append(dict(item, installed=installed.get(item["key"], [])))
        items.sort(key=_install_order)
        result = _page(items, actor, args)
        result.update(sources=[repos.headers(s) for s in sources.values()
                               if not s.get("removed") and (s["enabled"] or repos.administrative(grant))],
                      environments=envs,
                      can_manage=repos.administrative(grant), count=len(items),
                      **_recommend(db, grant, envs, entries=entries, target=env))
    result["nodes"] = store_install.targets(db, actor, env)
    result["hint"] = ("按用户指定环境或 recommended_environment 预览安装。已订阅的本机配方按需装配，直接预览套件即可，无需自行找主机或登记来源。"
                      "不同软件源的套件各自独立，按返回的完整 key 选择，同名时核对来源，不自动增加其他源的应用。"
                      "整套安装优先选 suite，节点工具选 toolkit。用 options(intent=install,item=条目 key,environment=目标环境)，"
                      "工具包可指定 node。preview 会列出缺失依赖的唯一已授权提供方，多个候选或无法交付时请核对缺项。"
                      "混合套件按步骤识别普通部署、Registry 上架和 OIC 安装。缺少 inputs 时，在 changes.inputs[条目 ID] 提供所列短标识后重新预览。"
                      "同一环境的安装须逐项执行，等上一个操作结束再提交下一个。")
    if "standard_oi" in result:
        result["hint"] += ("标准 OI 在 standard_oi.environment，可直接选择目标应用，RA 和全家桶另有 agent_item、suite_item 快捷入口。"
                           "included 是发行说明，components 是登记记录，均不代表实时可用。用 preview(ref) 核对复用，no_change 无需提交。"
                           "确认后 apply 原计划，用 get_operation 跟进至终态。")
    return result


def _page(data, actor, args):
    require(type(args.get("limit", 10)) is int and 0 < args.get("limit", 10) <= 50
            and isinstance(args.get("cursor", ""), str), "invalid_paging")
    return page(data, actor, args)


def _matches(item, query):
    return query.casefold() in " ".join([item[k] for k in ("key", "name", "category", "description", "kind")]
                                        + item.get("requires", [])).casefold()


def _scope(rows):
    return digest({key: repos.headers(row) for key, row in rows.items()})


def options(db, actor, args):
    fields(args, "", "intent area query item environment node source_id cursor limit")
    intent = args.get("intent", "install")
    require(intent in ACTIONS, "invalid_intent")
    env, node = args.get("environment"), args.get("node")
    query = args.get("query", "")
    require(isinstance(query, str), "invalid_query")
    if node is not None:
        label(node)
    with db.atomic():
        grant, rows, envs = _rows(db, actor)
        choices = []
        recommendation = {}
        if intent in repos.SOURCE_ACTIONS:
            require(repos.administrative(grant), "denied")
            for sid in ([""] if intent == "store_add" else rows):
                if sid and (rows[sid].get("removed") or rows[sid].get("local_delivery")
                            or args.get("source_id", sid) != sid):
                    continue
                choices.append(dict(intent=intent, source_id=sid, title=rows[sid]["name"] if sid else "添加软件源",
                                    parameter="changes", required=["url"] if not sid else [],
                                    optional=["revision"] if intent in ("store_sync","store_add") else []))
        else:
            require(not env or env in envs, "denied")
            recommendation = _recommend(db, grant, envs)
            envs.sort(key=lambda n: n != recommendation["recommended_environment"])
            for src in rows.values():
                if not src["enabled"] or args.get("source_id", src["id"]) != src["id"]:
                    continue
                for item in _items(src).values():
                    if args.get("item", item["key"]) not in (item["key"], item["id"]) or not _matches(item, query):
                        continue
                    for target in ([env] if env else envs):
                        choices.append(dict(intent=intent, title=item["name"], kind=item["kind"], item=item["key"],
                                            environment=target, source_id=src["id"], version=item["version"],
                                            parameter="changes", optional=["mode"] + (["allow_partial"] if item["kind"] == "suite" else [])
                                            + (["node"] if item["kind"] != "app" and not node else [])
                                            + (["selections", "inputs"] if item["kind"] != "toolkit" else [])
                                            + (["placement"] if item["kind"] == "suite" or item["kind"] == "app"
                                               and not item.get("source", {}).get("package_kind") else []),
                                            **({"node":node} if node else {})))
        if intent == "install":
            choices.sort(key=_install_order)
        scope = _scope(rows)
        for choice in choices:
            choice["ref"] = "store-choice-" + digest([actor, choice, scope])[:40]
        result = _page(choices, actor, args)
        for choice in result["items"]:
            db.put("store_choice", choice["ref"], dict(choice, actor=actor, scope=scope, expires=now()+TTL))
    result.update(**recommendation, next="preview" if choices else "stop", hint=(
        "核对环境后用 preview(ref)。同一环境可并行预览，安装请串行提交。默认复用，no_change 时无需提交。"
        "安装时逐项用 changes.placement[条目id] 指定 strategy=auto 自动、reuse 仅复用或 new 独立新建。"
        "指定复用实例时同时填步骤 placement.candidates 中的 ref。其他候选用 changes.selections[条目id]，缺少标识时补 changes.inputs[条目id]。明确升级或修复时传 changes.mode=update 或 repair。"
        "缺少必要输入时停止。仅对套件且用户允许跳过缺项时传 changes.allow_partial=true。工具包和单应用省略该字段。"
        if choices and intent=="install" else "添加用 changes.url，固定分支或完整提交用 changes.revision。"
        if choices else "请用 inspect(view=store) 核对软件源、条目和目标环境。"))
    return result


def _steps(steps):
    result = []
    for row in steps:
        out = {k: row[k] for k in ("id","kind","name","state","code","application","deployment",
                                   "revision","operation_id","requires","missing","node","release_id",
                                   "source","slot","assembly","hint","placement","candidates","selected","image","repository",
                                   "management","inputs","registry","package_kind","distribution_version",
                                   "publisher","instance_ref","delivery_action","delivery_stage","registered","delivery") if k in row}
        state = row["state"]
        out["action"] = row.get("planned_action", state if state != "waiting" else "install")
        out["status"] = state
        if row.get("code"):
            out["hint"] = row.get("hint") or row["code"]
        result.append(out)
    return result


def preview(db, actor, args):
    from manager import store_install
    fields(args, "ref", "changes")
    changes = args.get("changes", {})
    require(isinstance(changes, dict))
    with db.atomic():
        grant, rows, envs = _rows(db, actor)
        choice = db.get("store_choice", label(args["ref"]))
        require(choice["actor"] == actor, "denied")
        require(choice["scope"] == _scope(rows) and choice["expires"] >= now(), "stale_option")
        plan = dict(actor=actor, choice=choice, expires=now()+TTL, intent=choice["intent"])
    sid = choice["source_id"]
    if choice["intent"] != "install":
        require(repos.administrative(grant), "denied")
        source = repos.modify(db, actor, choice["intent"], rows.get(sid), changes, rows)
        plan.update(source=source)
        result = dict(state="ready", source=repos.headers(source))
        if source.get("local_recipes") and choice["intent"] in ("store_add", "store_sync"):
            result["hint"] = "确认即信任所列固定源码在本机运行。仅在安装时按需构建，不会自动安装或改动现有部署。"
    else:
        fields(changes, "", "mode node allow_partial selections inputs placement")
        require(isinstance(changes.get("placement", {}), dict), "invalid_input")
        env = choice["environment"]
        require(env in envs, "denied")
        grant.check("preflight", {"environment":env})
        source = rows[sid]
        items = _items(source)
        item = items[choice["item"].split("/")[1]]
        node = changes.get("node", choice.get("node"))
        if node is not None:
            label(node)
        mode = changes.get("mode", "install")
        partial = changes.get("allow_partial", False)
        require(mode in ("install","update","repair") and type(partial) is bool
                and (not partial or item["kind"]=="suite"), "invalid_install_mode")
        result = store_install.preview(db, actor, item, items, env, node, mode=mode, allow_partial=partial,
                                       subscription=source, inputs=changes.get("inputs"),
                                       selections=changes.get("selections", {}), placement=changes.get("placement", {}))
        if pending := result.pop("_native", {}):
            plan["_native"] = pending
        steps = result.pop("steps")
        for step in steps:
            step.setdefault("planned_action", mode if step["state"] in ("waiting", "install") else step["state"])
            if step["kind"] in ("app","oiapp"):
                step["catalog_version"] = items[step["id"]]["version"]
        node = result.get("node") or node or next((s.get("node") for s in steps if s.get("node")), None)
        plan.update(item=item["key"], version=item["version"], environment=env, node=node, steps=steps,
                    mode=mode, commit=source["commit"], fingerprint=source["fingerprint"])
        result.update(steps=_steps(steps), item=item["key"], environment=env, node=node, mode=mode,
                      source=repos.headers(source))
    if result.get("state") != "ready":
        return dict(result, next="stop")
    ref = new("store-plan")
    db.put("store_plan", ref, plan)
    return dict(result, approval="approved", plan_ref=ref, next="apply")


def _receipt(row):
    result = {key:row[key] for key in ("operation_id","plan_ref","status","intent","item","version","environment",
                                       "node","code","commit","mode","partial","created_at","updated_at") if key in row}
    if row.get("intent") == "install" and row["status"] == "succeeded" and not row.get("partial"):
        # advance() verifies a complete plan before committing the success receipt.
        # Keep the evidence before verbose steps for clients with a limited preview.
        steps = row.get("steps", [])
        result["completion"] = dict(
            reused=[s["id"] for s in steps if s["state"] == "reuse"],
            installed=[s["id"] for s in steps if s["state"] == "succeeded"],
            checked_at=row.get("updated_at"),
            scope="安装结束时已核验计划内成员。需要实时状态时用 healthcheck 检查目标部署。"
                  "安装回执不代表已对外开放。管理网关为空时仍可有本机入口。")
    if row.get("source"):
        result["source"] = repos.headers(row["source"])
    result["steps"] = _steps(row.get("steps", []))
    if row["status"] in ("queued","running"):
        result.update(next="get_operation", next_input={"operation_id": row["operation_id"]},
                      hint="先等待几秒，再用 operation_id 查询。Code Mode 可用 tools.sleep(3000)，避免空转和重复提交。读取超时仍用同一操作号，不加其他参数，不重新提交。等本次完成再提交同一环境的下一项。")
    elif row.get("partial"):
        result.update(hint="已按批准的范围处理可安装项。仍有跳过项，整套未完成。")
    return result


def _access(grant, row):
    require(grant.actor==row["actor"], "denied")
    if row["intent"] == "install":
        grant.check("get_operation", {"environment":row["environment"]})
    else:
        require(repos.administrative(grant), "denied")


def apply(db, actor, args):
    fields(args, "plan_ref confirm")
    require(args["confirm"] is True, "confirmation_required")
    ref = label(args["plan_ref"])
    with db.atomic():
        grant, rows, envs = _rows(db, actor)
        plan = db.get("store_plan", ref)
        _access(grant, plan)
        if "operation_id" in plan:
            return _receipt(db.get("store_op", plan["operation_id"]))
        require(plan["expires"]>=now(), "plan_expired")
        require(_scope(rows)==plan["choice"]["scope"], "stale_option")
        op_id = new("store-op")
        if plan["intent"] == "install":
            require(plan["environment"] in envs, "denied")
            require(not any(op.get("environment")==plan["environment"] and op["status"] in ("queued","running")
                            for op in db.all("store_op").values()), "store_target_busy")
            if plan.get("_native"):
                from manager import store_native
                store_native.accept(db, plan)
            status = "queued"
        else:
            source = plan["source"]
            db.put("store_source", source["id"], source)
            status = "succeeded"
        plan.update(operation_id=op_id)
        plan.pop("_native", None)
        row = dict(plan, status=status, plan_ref=ref, created_at=now(), updated_at=now())
        db.put("store_plan", ref, plan)
        db.put("store_op", op_id, row)
    return _receipt(row)


def interact(db, actor, action, args):
    if action == "inspect":
        return search(db, actor, args)
    if action == "options":
        return options(db, actor, args)
    if action == "preview":
        try:
            return preview(db, actor, args)
        except Refusal as error:
            if error.code == "denied":
                raise
            from manager.interaction import HINT as shared
            return dict(state="blocked", code=error.code, next="stop",
                        hint=HINT.get(error.code) or shared.get(error.code) or "请核对软件源格式和目标运行条件。")
    if action == "apply":
        return apply(db, actor, args)
    grant = Grant(db.site(), actor)
    if action == "history":
        fields(args, "view", "environment cursor limit")
        ops = []
        for row in db.all("store_op").values():
            if row["actor"] == actor and ("environment" not in args or row.get("environment")==args["environment"]):
                _access(grant, row)
                ops.append(_receipt(row))
        ops.sort(key=lambda op: (op["created_at"], op["operation_id"]), reverse=True)
        return _page(ops, actor, args)
    fields(args, "", "operation_id plan_ref")
    require(len(args) == 1)
    key = args.get("operation_id")
    if not key:
        plan = db.get("store_plan", label(args["plan_ref"]))
        _access(grant, plan)
        key = plan.get("operation_id")
        require(key, "not_submitted")
    row = db.get("store_op", label(key))
    _access(grant, row)
    return _receipt(row)

def tick(db):
    """One checkpoint per operation. Other replicas never race a running host adapter."""
    from manager import store_install
    pending = db.store_pending()
    for op_id in pending:
        lock = db._lock_key(op_id)
        if not db.db.execute("SELECT pg_try_advisory_lock(%s::bigint)",lock).fetchone()[0]:
            continue
        try:
            row = db.get("store_op", op_id)
            if row["status"] not in ("queued", "running"):
                continue
            if row["status"] == "queued":
                row.update(status="running", updated_at=now())
                db.put("store_op", op_id, row)
            previous = digest(row)
            try:
                grant, sources, _ = _rows(db, row["actor"])
                _access(grant, row)
                source = sources.get(row["choice"]["source_id"])
                require(source and source["enabled"], "catalog_disabled")
                if any(s["kind"] == "oiapp" for s in row["steps"]):
                    require(source["fingerprint"] == row["fingerprint"], "stale_plan")
                result = store_install.advance(db, row["actor"], row["environment"], row["node"],
                                               row["steps"], op_id)
            except Refusal as exc:
                result = dict(status="failed", code=exc.code)
            except (OSError, TypeError, KeyError, ValueError, IndexError):
                result = dict(status="unknown", code="store_result_unconfirmed")
            row.update(result)
            if digest(row) == previous:
                continue
            row.update(updated_at=now(), partial=any(s["state"]=="skipped" for s in row["steps"]))
            with db.atomic():
                db.put("store_op", op_id, row)
                if row["status"] == "succeeded":
                    for step in row["steps"]:
                        if step["kind"] not in ("app", "oiapp") or step["state"] not in ("succeeded", "reuse"):
                            continue
                        member = row["choice"]["source_id"] + "/" + step["id"]
                        if member != row["item"]:
                            db.put("store_installation", digest([member, row["environment"], None]),
                                   dict(key=member, node=None, environment=row["environment"], via=row["item"],
                                        status="succeeded", version=step["catalog_version"], operation_id=op_id,
                                        fingerprint=row["fingerprint"], commit=row["commit"]))
                    key = digest([row["item"], row["environment"], row["node"]])
                    db.put("store_installation", key, dict(
                        key=row["item"], environment=row["environment"], version=row["version"],
                        node=row["node"], status="partial" if row["partial"] else "succeeded",
                        operation_id=op_id, fingerprint=row["fingerprint"], commit=row["commit"]))
        finally:
            if not db.db.closed:
                db.db.execute("SELECT pg_advisory_unlock(%s::bigint)",lock)
    return bool(pending)
