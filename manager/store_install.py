"""App Center composition over approved deployment slots and trusted node adapters.

The caller stores the steps in its own operation journal. A single tick advances
at most one write and returns control to the existing publication executor. The
store cannot submit scripts, supply runtime commands or replace a shared binding.
"""
import os
from pathlib import Path
import re
import subprocess

from manager import assembly, interaction, store_reuse
from manager.placement import isolated
from manager.options import Catalog
from manager.plan import deployment_ref, proposal
from manager.state import Grant
from sdk.contract import Refusal, compact, digest, fields, label, loads, require


HINTS = {
    "runtime_platform_unavailable": "运行工具未提供当前系统和架构的版本，请选受支持的执行器。",
    "runtime_download_failed": "请检查执行器访问运行工具发布仓库的网络。",
    "runtime_digest_mismatch": "运行工具摘要不符，已终止构建。请核对可信版本。",
    "source_binding_conflict": "现有运行位置或依赖已绑定其他来源，请先核对仓库与固定版本。",
    "github_app_required": "该来源需要 GitHub 授权。请在设置绑定可读取该仓库的 GitHub App，再重新加载本机来源。",
    "source_missing": "本机缺少配方所需的源码，检查锁定提交和仓库读取权限。",
    "source_unavailable": "无法取得已登记的源码，请检查仓库网络或本机缓存。",
    "github_revision_changed": "收到的源码与锁定版本不同。请核对仓库和发布配方。",
    "store_node_required": "从当前环境的授权节点中选择适用的目标；若无候选，请先接入节点。",
    "store_adapter_required": "目标节点还没有配置受托安装程序。",
    "store_adapter_offline": "无法连接节点安装程序，先核实节点状态。",
    "store_capability_denied": "节点未提供这项能力或未允许此安装操作。",
    "store_platform_mismatch": "目标系统不匹配，请核对节点平台和工具包支持范围。",
    "store_probe_required": "目标机未配置这项能力的检查程序。",
    "store_probe_failed": "无法确定这项能力是否就绪，请检查本机探针和运行权限。",
    "store_installer_required": "节点缺少此能力，请先配置对应的受托安装程序。",
    "store_binding_required": "请给这个环境绑定已核准的条目来源。",
    "store_binding_conflict": "同一应用出现多个安装目标，请核对条目和运行位置。",
    "source_or_slot_required": "当前环境没有匹配的发布方案，请核对来源和目标环境。",
    "store_source_required": "条目缺少可部署的仓库或固定版本镜像，请核对软件源。",
    "store_slot_required": "应用已登记，当前环境没有可用运行位置。请切换环境或接入部署池。",
    "store_new_slot_required": "没有独立的空闲部署位置。请增加独立位置和存储，或改选复用。原实例不会被替换。",
    "store_binding_unconfirmed": "无法确认使用所选实例。请核对应用清单的依赖和提供方配置，再重新预览。",
    "store_rebind_required": "复用现有应用会沿用原依赖。要使用新实例，请为消费方也选择独立新建，或单独迁移绑定。",
    "state_selection_required": "请在此步骤的 placement.state_choices 中分别选择数据和设备身份，在 changes.placement[条目id].state_mounts[单元][键] 传入 strategy 和所选 ref。",
    "unsupported_state_provider": "此安装目标未提供独立数据或设备身份配置。请使用已配置这些选项的运行位置。",
    "store_github_pool_required": "当前环境没有可用的仓库部署池，请选择已接入构建节点的环境。",
    "store_manifest_mismatch": "仓库中找不到声明的应用清单，请核对路径和分支。",
    "store_image_host_required": "当前环境没有 Docker 运行节点，请选择其他环境或接入节点。",
    "store_image_pin_required": "无法固定镜像版本，请确认节点能读取镜像，或使用已拉取的固定版本。",
    "store_image_port_required": "无法确定唯一的 TCP 服务端口，请在软件源的镜像声明中指定 port。",
    "store_image_conflict": "当前环境的镜像或运行位置已被占用，请核对已有部署。",
    "pool_full": "目标环境可用位置不足，请增加容量或切换环境。",
    "admissions_paused": "此环境已暂停新部署，请选择其他环境或恢复接入。",
    "deployment_inputs_required": "缺少运行配置，请先补齐列出的输入再安装。",
    "unsupported_database_version": "镜像版本与现有数据服务适配器不匹配，请核对版本和存储配置。",
    "image_changed": "镜像与已固定的版本不一致，请核对来源后重新预览。",
    "store_external_service": "现有服务只能复用，请到原管理端执行更新。",
    "stale_option": "已选目标发生变化，请重新加载安装预览。",
    "denied": "当前身份缺少此操作的授权，请核对应用和目标环境的管理范围。",
    "select_source_or_slot": "存在多个来源或部署位置，请先明确目标。",
    "deployment_review_required": "已有部署无法直接复用，请先检查其归属和健康状态。",
    "ambiguous_provider": "有多个可提供此依赖的应用，请明确选择提供方或在环境中绑定后再安装。",
    "dependency_blocked": "请先处理所依赖组件的阻塞项，再重新预览。",
}


def targets(db, actor, environment=None):
    site = db.site()
    grant = Grant(site, actor)
    grant.check("status", {})
    rows = []
    for env, config in site["environments"].items():
        if (not grant.has("environments", env) or config.get("offline") or config.get("taken_over")
                or environment and environment != env):
            continue
        for node, target in config.get("store_nodes", {}).items():
            if grant.has("store_nodes", node):
                rows.append(dict(environment=env, node=label(node), name=target.get("name", node),
                                 platform=target["platform"]))
    return rows


def _flatten(root, items):
    done, visiting, apps, caps = set(), set(), [], {}

    def walk(entry):
        key = label(entry["id"])
        require(key not in visiting, "dependency_cycle")
        if key in done:
            return
        visiting.add(key)
        kind = entry["kind"]
        if kind == "suite":
            require(entry.get("members") and len(visiting) <= 32, "invalid_suite")
            for member in entry["members"]:
                require(member in items, "store_member_missing")
                walk(items[member])
        elif kind == "toolkit":
            require(entry.get("requires"), "invalid_toolkit")
            for cap in entry["requires"]:
                permitted = set(entry["platforms"])
                caps[label(cap)] = caps.get(cap, permitted) & permitted
        else:
            require(kind == "app", "invalid_store_kind")
            for dependency in entry.get("requires", []):
                require(dependency in items and items[dependency]["kind"] == "app", "store_member_missing")
                walk(items[dependency])
            apps.append(entry)
        visiting.remove(key)
        done.add(key)

    walk(root)
    return apps, caps


def _host(profile, caps, *, policy=None, request_id=None):
    argv = profile.get("argv")
    require(isinstance(argv, list) and argv and all(isinstance(s, str) and s for s in argv)
            and Path(argv[0]).is_absolute() and Path(argv[0]).suffix.lower() not in (".bat", ".cmd"),
            "store_adapter_required")
    timeout = profile.get("timeout", 600)
    require(type(timeout) is int and 0 < timeout <= 7200, "invalid_adapter_timeout")
    args = dict(action="inspect", capabilities=caps)
    if request_id:
        args.update(action="install", policy=policy, request_id=request_id)
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        "HOME", "PATH", "USERPROFILE", "WINDIR", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR",
        "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "LOCALAPPDATA", "APPDATA",
    )}
    problem = "outcome_unknown" if request_id else "store_adapter_offline"
    try:
        result = subprocess.run(
            argv, input=compact(args).encode(), timeout=timeout, capture_output=True, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        require(result.returncode == 0 and len(result.stdout) <= 65536, problem)
        reply = loads(result.stdout.decode("utf-8-sig"))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise Refusal(problem) from None
    require(isinstance(reply, dict) and reply.get("platform") == profile["platform"],
            "store_platform_mismatch")
    revision = reply.get("policy")
    require(isinstance(revision, str) and re.fullmatch("[a-f0-9]{64}", revision), problem)
    require(policy is None or revision == policy, "stale_plan")
    values = reply.get("capabilities")
    require(isinstance(values, dict) and set(values) == set(caps), problem)
    for item in values.values():
        require(isinstance(item, dict) and item.get("state") in
                ("ready", "missing", "blocked", "failed", "unknown"), problem)
    return revision, values


def _capabilities(env, grant, environment, node, caps):
    profiles = env.get("store_nodes", {})
    if not node:
        choices = [n for n, p in profiles.items() if grant.has("store_nodes", n)
                   and all(p["platform"] in platforms for platforms in caps.values())]
        if len(choices) == 1:
            node = choices[0]
    profile = profiles.get(node) if node and grant.has("store_nodes", node) else None
    rows, probes = [], []
    for cap, platforms in caps.items():
        row = dict(id=cap, name=cap, kind="capability", state="blocked", node=node)
        if not profile:
            row["code"] = "store_node_required"
        elif profile["platform"] not in platforms:
            row["code"] = "store_platform_mismatch"
        elif cap not in profile.get("capabilities", []):
            row["code"] = "store_capability_denied"
        else:
            probes.append(cap)
        rows.append(row)
    if probes:
        try:
            policy, checks = _host(profile, probes)
        except Refusal as err:
            for row in rows:
                row.setdefault("code", err.code)
            return rows
        for row in rows:
            if row["id"] not in checks:
                continue
            result = checks[row["id"]]
            row.update(_policy=policy, _profile=digest(profile))
            if result["state"] == "ready":
                row.update(state="reuse")
            elif result["state"] == "missing":
                try:
                    grant.approved("deploy", dict(environment=environment))
                    row.update(state="install")
                except Refusal as err:
                    row.update(code=err.code)
            else:
                row.update(code=label(result.get("code", "store_probe_failed")))
    return rows


def _profile(site, grant, environment, node, row):
    key = row.get("node")
    require(key and (not node or key == node) and grant.has("store_nodes", key), "denied")
    profile = site["environments"][environment].get("store_nodes", {}).get(key)
    require(profile and digest(profile) == row["_profile"], "stale_plan")
    return profile


def _install(db, actor, environment, node, row, key):
    site = db.site()
    grant = Grant(site, actor)
    grant.approved("deploy", dict(environment=environment))
    profile = _profile(site, grant, environment, node, row)
    cap = row["id"]
    _, response = _host(profile, [cap], policy=row["_policy"], request_id=key)
    state = response[cap]["state"]
    require(state != "unknown", "outcome_unknown")
    require(state == "ready", label(response[cap].get("code", "store_installer_failed")))
    # Never promote an install receipt without an independent probe.
    _, checked = _host(profile, [cap], policy=row["_policy"])
    require(checked[cap]["state"] == "ready", "store_verification_failed")
    row.update(state="succeeded")


def _choose(catalog, environment, entry, step, selection, choices, kind):
    prefix = [str(catalog.db.site_id), catalog.grant.actor, environment, entry["key"], kind]
    refs = {kind + "-" + digest([prefix, name])[:28]: name for name in sorted(choices)}
    step["candidates"] = [dict(ref=k, name=v) for k, v in refs.items()]
    require(selection, "select_source_or_slot")
    require(selection in refs, "stale_option")
    step["selected"] = selection
    return refs[selection]


def _source(catalog, environment, entry, step, selection):
    env = catalog.site["environments"][environment]
    binding = env.get("store_bindings", {}).get(entry.get("key"))
    if binding:
        require(binding in catalog.sources, "store_binding_required")
        return label(binding)
    matches = []
    for k, source in catalog.sources.items():
        raw = catalog.site["sources"][k]
        manifest = catalog.apps.get(source["project"], {}).get("manifest", raw.get("manifest"))
        if store_reuse.matches(raw, entry, manifest):
            matches.append(k)
    active = [k for k in matches if catalog.sources[k]["registered"]]
    matches = active or matches
    if len(matches) > 1:
        located = {slot["project"] for slot in catalog.choices["slots"] if slot["environment"] == environment}
        matches = [src for src in matches if catalog.sources[src]["project"] in located] or matches
    if len(matches) > 1:
        return _choose(catalog, environment, entry, step, selection, matches, "source")
    require(not selection or selection.startswith("slot-")
            or not matches and selection.startswith("manifest-"), "stale_option")
    return matches[0] if matches else None


def _automatic(catalog, environment, entry, step, context, selection=None):
    require(not step.get("_state_mounts"), "unsupported_state_provider")
    descriptor = entry.get("source", {})
    if descriptor.get("repository"):
        standard = catalog.site.get("standard_oi", {})
        if standard.get("environment") == environment and entry.get("official"):
            error = standard.get("unavailable", {}).get(entry["id"])
            if error:
                raise Refusal(error)
        from manager import store_github
        step["repository"] = descriptor["repository"]
        store_github.plan(catalog, environment, entry, step, context, selection=selection)
    elif descriptor.get("image"):
        from manager import store_images
        store_images.plan(catalog, environment, entry, step, context)
    else:
        raise Refusal("store_binding_required" if not entry.get("official") else "store_source_required")


def _public_assembly(rows):
    return [{k: v for k, v in part.items() if k in ("dependency", "action", "share", "provider_name")}
            for part in rows]


def _pin_change(catalog, environment, step, choice, mode):
    item, action, inputs, create = choice
    require(not item.get("readonly"), "read_only")
    require(action == "publish" and "revision" in inputs, "individual_preview_required")
    require(not item.get("requires_digest_approval"), "approval_required")
    ref = deployment_ref(environment, item["name"])
    scope = dict(project=step["application"], deployment=ref, environment=environment)
    if create:
        catalog.grant.approved("save_project", create)
    catalog.grant.approved("publish", scope)
    catalog.grant.check("get_operation", scope)
    source = catalog.site["sources"][step["source"]]
    revision = inputs["revision"]
    if mode == "repair" and "deployment" in inputs:
        revision = step["revision"]
        require(revision in item["revisions"], "source_binding_conflict")
    checksum = source["revisions"][revision]["digest"]
    step.update(_choice=item["ref"], _digest=checksum, deployment=ref,
                slot=item["name"], revision=revision)
    if "deployment" in inputs:
        plan = proposal(catalog.db, catalog.site, catalog.grant, "publish", dict(inputs, revision=revision))
        step.update(state="install", assembly=_public_assembly(plan["effect"]["assembly"]))


def _providers(catalog, environment, entries, items, options):
    """Index pinned launch choices in this catalog. Never auto-import another repository."""
    requested = {entry["id"] for entry in entries}
    active = {d["project"] for d in catalog.deps.values() if d["environment"] == environment}
    sources = {}
    for entry in items.values():
        if entry["kind"] != "app" or entry["id"] in requested or entry.get("source", {}).get("package_kind"):
            continue
        try:
            source = _source(catalog, environment, entry, {}, None)
        except Refusal:
            continue
        if source:
            sources.setdefault(source, []).append(entry)
    candidates = {}
    for choice in options:
        row = choice[0]
        app, source = row["application"], row.get("source")
        if app in active or source not in sources or len(sources[source]) != 1:
            continue
        entry = sources[source][0]
        step = dict(id=entry["id"], name=entry["name"], kind="app", state="blocked",
                    application=app, source=source,
                    placement=dict(strategy="auto", options=["auto", "reuse", "new"], candidates=[]))
        try:
            _pin_change(catalog, environment, step, choice, "install")
        except Refusal:
            continue
        candidates.setdefault(app, []).append((choice, step))
    for app, matches in candidates.items():
        if len(matches) == 1:
            yield matches[0]


def _overrides(step):
    return {k: step["_" + k] for k in ("bindings", "state_mounts") if step.get("_" + k)}


def _state_choices(catalog, environment, step, claims):
    """Preview even a waiting consumer's mounts, independently of service placement."""
    from providers import state_mounts
    slot = catalog.site["environments"][environment]["slots"][step["slot"]]
    requested = step.get("_state_mounts", {})
    if not requested and not any(u.get("state_mounts") for u in slot.get("units", {}).values()):
        return
    dep = dict(project=step["application"], environment=environment, deployment=step["deployment"],
               name=step["slot"], state="new")
    try:
        pins, choices = state_mounts.resolve(catalog.db, catalog.site, catalog.grant, slot, dep, requested)
        step["placement"]["state_choices"] = choices
    except Refusal as exc:
        step["placement"]["state_choices"] = exc.details.get("state_choices", [])
        raise
    # Two consumers in the same preview are not yet visible to the journal.
    requested_claims = {claim for unit in pins.values() for pin in unit.values() for claim in pin["claims"]}
    require(claims.isdisjoint(requested_claims), "state_in_use")
    claims.update(requested_claims)


def _placements(entries, selections, placement):
    result = {}
    for entry in entries:
        key = entry["id"]
        demand = placement.get(key, {"strategy": "auto"})
        fields(demand, "", "strategy ref state_mounts")
        require(isinstance(demand.get("state_mounts", {}), dict), "invalid_state_selection")
        strategy, selection = demand.get("strategy", "auto"), selections.get(key, "")
        require(strategy in ("auto", "reuse", "new"), "invalid_input")
        ref = demand.get("ref")
        if "ref" in demand:
            require(strategy == "reuse" and isinstance(ref, str) and 0 < len(ref) <= 127
                    and ref.startswith("reuse-") and (not selection or selection == ref), "invalid_input")
        if selection.startswith("reuse-"):
            require(strategy != "new", "invalid_input")
        elif selection:
            require(strategy != "reuse", "invalid_input")
        result[key] = dict(strategy=strategy, options=["auto", "reuse", "new"], candidates=[])
        if ref:
            result[key]["ref"] = ref
    return result


def _apps(db, site, grant, environment, entries, mode, selections, items, issues=None, *, placement=None):
    if not entries:
        return []
    env = site["environments"][environment]
    catalog = Catalog(db, site, grant)
    output, apps, context = [], {}, {}
    placements = _placements(entries, selections, placement or {}) if mode == "install" else {}
    existing = store_reuse.resolve(catalog, environment, entries, mode, selections, placements)
    for entry in entries:
        mounts = (placement or {}).get(entry["id"], {}).get("state_mounts")
        if entry["id"] in existing:
            step = existing[entry["id"]]
            if mounts and step["state"] == "reuse":
                step.update(state="blocked", code="state_change_requires_handoff",
                            hint="复用服务会保留已有数据和设备身份。请选择独立新建，或先完成交接。")
            output.append(step)
            continue
        selection = selections.get(entry["id"])
        step = dict(id=entry["id"], name=entry["name"], kind="app", state="blocked")
        if entry["id"] in placements:
            step["placement"] = placements[entry["id"]]
        if mounts:
            step["_state_mounts"] = mounts
        fresh = step.get("placement", {}).get("strategy") == "new"
        output.append(step)
        try:
            if issues and entry["id"] in issues:
                raise Refusal(issues[entry["id"]])
            source = _source(catalog, environment, entry, step, selection)
            if not source:
                require(not selection or selection.startswith("manifest-")
                        and entry.get("source", {}).get("repository"), "stale_option")
                _automatic(catalog, environment, entry, step, context, selection)
                continue
            app = catalog.sources[source]["project"]
            require(app not in apps, "store_binding_conflict")
            step.update(source=source, application=app)
            choices = [s for s in catalog.by_app[app] if s["source"] == source]
            require(len(choices) == 1, "source_binding_conflict")
            catalog.by_app[app] = choices
            active = [] if fresh else [d for d in catalog.deps.values()
                      if d["project"] == app and d["environment"] == environment]
            if active and mode != "install" and (len(active) > 1 or selection and selection.startswith("slot-")):
                slot = _choose(catalog, environment, entry, step, selection, [d["name"] for d in active], "slot")
                active = [d for d in active if d["name"] == slot]
            require(len(active) <= 1, "select_source_or_slot")
            if active:
                require(not mounts, "state_change_requires_handoff")
                dep = active[0]
                require(dep["state"] == "running" and not dep.get("handed_off"), "deployment_review_required")
                current = db.get("release", dep["release_id"])
                require(current["source"] == source, "source_binding_conflict")
                step.update(deployment=dep["deployment"], revision=current["revision"],
                            slot=dep["name"], release_id=dep["release_id"])
                if dep.get("health") != "healthy":
                    require(mode == "repair", "deployment_review_required")
                elif mode != "update" or current["revision"] == catalog.sources[source].get("current"):
                    step.update(state="reuse")
                    continue
            options = [c for c in catalog.proposals(dict(intent="update" if active else "launch",
                                                        application=app, environment=environment))
                       if c[0].get("source") == source and (not active or c[0]["name"] == step["slot"])]
            if fresh:
                options = [c for c in options if isolated(db, env, environment, c[0]["name"])]
            if not active and (not options or options[0][1] == "publish_github"):
                require(not selection or step.get("selected"), "stale_option")
                raw = site["sources"][source]
                if fresh and raw.get("github") and any(d["environment"] == environment and d["project"] == app
                                                      for d in catalog.deps.values()):
                    raise Refusal("store_new_slot_required")
                if raw.get("github") or raw.get("store_image"):
                    _automatic(catalog, environment, entry, step, context)
                    continue
                if (not selection and not env.get("store_bindings", {}).get(entry["key"])
                        and entry.get("source", {}).get("image") and app != entry["id"]):
                    # A template pinned to a different environment (including its
                    # data directory) must never be cloned into this environment.
                    step.pop("source")
                    step.pop("application")
                    _automatic(catalog, environment, entry, step, context)
                    continue
            require(options, "store_new_slot_required" if fresh else "store_slot_required")
            if len(options) > 1:
                slot = _choose(catalog, environment, entry, step, selection,
                               [opt[0]["name"] for opt in options], "slot")
                options = [opt for opt in options if opt[0]["name"] == slot]
            require(not selection or step.get("selected") == selection, "stale_option")
            _pin_change(catalog, environment, step, options[0], mode)
            if not active:
                apps[app] = step
        except Refusal as exc:
            step.update(state="blocked", code=exc.code)
            if exc.details.get("missing"):
                step["missing"] = exc.details["missing"]

    # Explicit requests apply to consumers as well as the provider's own step.
    # An automatic choice must never reconnect a consumer to the old deployment.
    chosen = {s["id"]: s for s in output if s.get("placement", {}).get("strategy", "auto") != "auto"
              or s.get("selected", "").startswith("reuse-")}
    for step in output:
        if step.get("_choice") or step["state"] == "blocked":
            continue
        requires = set(items[step["id"]].get("requires", []))
        current = catalog.deps.get(step.get("deployment"), {}).get("bindings", {})
        if step.get("_github"):
            current = step["_github"].get("bindings", {})
        for name, provider in chosen.items():
            if name == step["id"]:
                continue
            targets = {b.get("provider", b.get("ref")) for b in current.values()}
            if name not in requires and not any(t in catalog.deps
                    and catalog.deps[t]["project"] == provider.get("application") for t in targets):
                continue
            expected = provider.get("_resource") or provider.get("deployment")
            if not expected or provider["state"] != "reuse" or not any(
                    expected in (b.get("provider"), b.get("ref")) for b in current.values()):
                step.update(state="blocked", code="store_rebind_required", hint=HINTS["store_rebind_required"])
                break

    # Reuse ordinary suite planning: resources, contract roles, migrations and
    # release compatibility must not acquire a parallel set of store rules.
    if apps:
        providers = {}
        claims = set()

        def available(options):
            for choice, step in _providers(catalog, environment, entries, items, options):
                providers[step["application"]] = step
                yield choice

        def bind(app, spec):
            step = apps.get(app) or providers[app]
            _state_choices(catalog, environment, step, claims)
            projected = store_reuse.bind(catalog, environment, step, spec, chosen,
                                         items[step["id"]].get("requires", []))
            return _overrides(step), projected

        ordered = assembly._suite(catalog, environment, env, "store", "store", list(apps),
                                  selected={k: v["_choice"] for k, v in apps.items()},
                                  available=available if mode == "install" else None,
                                  bind=bind if mode == "install" else None)["items"]
        for result in ordered:
            app = result["application"]
            if app not in apps:
                apps[app] = providers[app]
        output = [row for row in output if row is not apps.get(row.get("application"))]
        prepared = []
        for result in ordered:
            step = apps[result["application"]]
            if result["state"] in ("ready", "waiting"):
                step["state"] = "waiting" if result["state"] == "waiting" else "install"
                if result.get("requires"):
                    step["requires"] = [apps[name]["id"] for name in result["requires"]]
                    if any(apps[name]["state"] == "blocked" for name in result["requires"]):
                        step.update(state="blocked", code="dependency_blocked")
                else:
                    step.update(assembly=result.get("assembly", []))
            else:
                step.update(code=result.get("code", "deployment_review_required"))
                if "missing" in result:
                    step["missing"] = result["missing"]
            prepared.append(step)
        # Static choices pin the original site hash. Complete them before any
        # dynamic placement extends that site's projected catalog.
        output = [s for s in output if not (s.get("_github") or s.get("_image"))] + prepared + [
            s for s in output if s.get("_github") or s.get("_image")]
    return output


def preview(db, actor, item, items, environment, node=None, *, allow_partial=False, mode="install", selections=None,
            subscription=None, inputs=None, placement=None):
    require(type(allow_partial) is bool and mode in ("install", "update", "repair"), "invalid_input")
    site = db.site()
    grant = Grant(site, actor)
    for action in ("status", "discover", "preflight"):
        grant.check(action, dict(environment=label(environment)))
    env = site["environments"].get(environment)
    require(env is not None and not env.get("offline") and not env.get("taken_over"), "environment_offline")
    apps, caps = _flatten(item, items)
    steps = _capabilities(env, grant, environment, node, caps)
    if selections is None:
        selections = {}
    require(isinstance(selections, dict)
            and all(isinstance(v, str) and 0 < len(v) <= 127 for v in selections.values()), "invalid_input")
    workers = [e for e in apps if e.get("source", {}).get("package_kind")]
    apps = [e for e in apps if e not in workers]
    if placement is None:
        placement = {}
    require(isinstance(placement, dict) and (not placement or mode == "install"), "invalid_input")
    bindings, issues = {}, {}
    if subscription and subscription.get("_profiles"):
        from manager import store_native
        bindings, issues = store_native.prepare(db, site, subscription, apps, environment, actor)
    extra = placement.keys() - {e["id"] for e in apps}
    if extra:
        # A ref returned for a transitive manifest dependency is also selectable.
        # Re-derive its membership; a request cannot inject an unrelated package.
        require(extra <= items.keys(), "invalid_input")
        baseline = _apps(db, site, grant, environment, apps, mode, selections, items, issues)
        inferred = {s["id"] for s in baseline} - {e["id"] for e in apps}
        require(extra <= inferred, "invalid_input")
        apps.extend(items[key] for key in sorted(extra))
    require(selections.keys() <= {e["id"] for e in apps + workers}, "invalid_input")
    while bindings:
        # A skipped member must neither grant a new slot nor contribute to
        # another member's pinned site hash. Re-plan without it before approval.
        from copy import deepcopy
        projected = deepcopy(site)
        store_native.materialize(projected, bindings)
        planned = _apps(db, projected, Grant(projected, actor), environment, apps, mode, selections, items, issues,
                        placement=placement)
        admitted = {s.get("application") for s in planned if s["state"] in ("install", "waiting")}
        excluded = bindings.keys() - admitted
        if not excluded or not allow_partial:
            break
        for app in excluded:
            del bindings[app]
            row = next(s for s in planned if s["id"] == app)
            if row["state"] == "blocked":
                issues[app] = row["code"]
    else:
        planned = _apps(db, site, grant, environment, apps, mode, selections, items, issues, placement=placement)
    steps.extend(planned)
    if workers or inputs is not None:
        from manager import store_workers
        store_workers.plan(db, grant, environment, workers, steps, selections, inputs, mode)
    require(steps, "invalid_store_item")
    blocked = [s for s in steps if s["state"] == "blocked"]
    pending = [s for s in steps if s["state"] in ("install", "waiting")]
    if blocked:
        for row in blocked:
            code = row["code"]
            row.setdefault("hint", HINTS.get(code) or interaction.HINT.get(code) or "需要核对组件的安装条件。")
        if (not allow_partial or not pending or
                any(s.get("placement", {}).get("strategy", "auto") != "auto"
                    or s.get("code") in ("store_rebind_required", "store_binding_unconfirmed") for s in blocked)):
            hint = blocked[0]["hint"] if len(steps) == 1 else f"有 {len(blocked)} 项需要处理，请按下面的提示核对后重新预览。"
            if any(r.get("candidates") and r["code"] != "select_existing_service" for r in blocked):
                hint += " 在 changes.selections 中按条目 id 填入所选候选的 ref。"
            return dict(state="blocked", steps=steps, code=blocked[0]["code"], hint=hint)
        for row in blocked:
            row.update(state="skipped")
    return dict(state="ready" if pending else "no_change", steps=steps, _native=bindings)


def _publish(db, actor, environment, step, key):
    # Atomically bind the child operation to the store step. A crash after
    # acceptance but before the outer progress update must re-open the same op.
    if "_image" in step and not db.get("store_child", key, False):
        from manager import store_images
        store_images.prepare(db, actor, environment, step)
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        child = db.get("store_child", key, False)
        if not child and "_github" in step:
            from manager import store_github
            require(not step.get("operation_id"), "stale_plan")
            operation_id = store_github.submit(db, actor, environment, step, key)
            grant = Grant(db.site(), actor)  # New project and slot grants materialize at submission.
            child = dict(operation_id=operation_id, assembly=step["assembly"])
            db.put("store_child", key, child)
        if not child:
            require(not step.get("operation_id"), "stale_plan")
            if "_image" in step:
                from manager import store_images
                store_images.enroll(db, actor, environment, step)
                site = db.site()
                grant = Grant(site, actor)
            args = dict(ref=step["_choice"], revision=step["revision"], **_overrides(step))
            if step.get("placement", {}).get("strategy") == "new" and "_image" not in step:
                require(isolated(db, site["environments"][environment], environment, step["slot"]),
                        "store_new_slot_required")
            plan = interaction.prepare(db, site, grant, args)
            require(plan["state"] == "ready", plan.get("code", "stale_plan"))
            require(plan.get("approval") == "approved", "approval_required")
            require(plan.get("source_digest") == step["_digest"] and plan["source"] == step["source"]
                    and plan["target"]["deployment"] == step["deployment"]
                    and plan["target"]["environment"] == environment, "stale_plan")
            parts = _public_assembly(plan.get("assembly", []))
            if "assembly" in step:
                require(step["assembly"] == parts, "stale_plan")
            op = interaction.apply(db, actor, dict(plan_ref=plan["plan_ref"], confirm=True))
            child = dict(operation_id=op["operation_id"], assembly=parts)
            db.put("store_child", key, child)
        op = db.get("operation", child["operation_id"])
        grant.check("get_operation", op)
        require(op["actor"] == actor and op["environment"] == environment
                and op["deployment"] == step["deployment"] and op["project"] == step["application"],
                "request_conflict")
        step.update(child, state="running")
        if op["status"] in ("queued", "running"):
            return
        require(op["status"] not in ("unknown", "waiting"), "outcome_unknown")
        require(op["status"] == "succeeded", op.get("code", "store_publish_failed"))
        require(op.get("release_id") and op.get("actual") == op["release_id"]
                and op.get("health") == "healthy", "store_verification_failed")
        step.update(state="succeeded", release_id=op["release_id"])


def _verify(db, grant, site, environment, node, steps):
    caps, cache = {}, {}
    for step in steps:
        if step["state"] == "skipped":
            continue
        if step["kind"] in ("registry", "oiapp"):
            from manager import store_workers
            store_workers.verify(db, grant, environment, step, steps)
        elif step.get("_reuse"):
            store_reuse.verify(db, site, grant, environment, step, cache=cache)
        elif step["kind"] == "capability":
            profile = _profile(site, grant, environment, node, step)
            caps[step["id"]] = step["_policy"]
        else:
            dep = db.get("deployment", step["deployment"])
            grant.check("status", dep)
            require(dep.get("release_id") == step["release_id"] and dep.get("health") == "healthy"
                    and dep["state"] == "running", "store_verification_failed")
    if caps:
        policy, result = _host(profile, list(caps))
        require(all(policy == pin and result[c]["state"] == "ready" for c, pin in caps.items()),
                "store_verification_failed")


def advance(db, actor, environment, node, steps, request_id):
    current = None
    try:
        site = db.site()
        grant = Grant(site, actor)
        grant.check("status", dict(environment=environment))
        env = site["environments"].get(environment)
        require(env is not None and not env.get("offline") and not env.get("taken_over"), "environment_offline")
        require(steps and not any(s["state"] in ("blocked", "failed", "unknown") for s in steps),
                "store_step_blocked")
        current = next((s for s in steps if s["state"] in ("install", "waiting", "running")), None)
        if current:
            if current["state"] != "running":
                cache = {}
                for row in steps:
                    if row.get("_reuse") and row["state"] == "reuse":
                        store_reuse.verify(db, site, grant, environment, row, cache=cache)
            key = digest([str(db.site_id), actor, request_id, environment, current["kind"], current["id"]])
            if current["kind"] in ("registry", "oiapp"):
                from manager import store_workers
                store_workers.advance(db, grant, environment, current, steps, key)
            elif current["kind"] == "capability":
                _install(db, actor, environment, node, current, key)
            else:
                _publish(db, actor, environment, current, key)
        if any(s["state"] in ("install", "waiting", "running") for s in steps):
            return dict(status="running", steps=steps)
        current = None
        _verify(db, grant, site, environment, node, steps)
        return dict(status="succeeded", steps=steps)
    except Refusal as exc:
        if exc.code == "busy":
            return dict(status="running", steps=steps)
        status = "unknown" if exc.code == "outcome_unknown" else "failed"
        if current:
            current.update(state=status, code=exc.code)
            if current["kind"] in ("registry", "oiapp"):
                from manager.store_workers import hint
                current["hint"] = hint(exc.code)
        return dict(status=status, code=exc.code, steps=steps)
