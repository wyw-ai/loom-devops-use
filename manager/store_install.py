"""App Center composition over approved deployment slots and trusted node adapters.

The caller stores the steps in its own operation journal. A single tick advances
at most one write and returns control to the existing publication executor. The
store cannot submit scripts, supply runtime commands or replace a shared binding.
"""
import os
from pathlib import Path
import re
import subprocess

from manager import assembly, interaction
from manager.options import Catalog
from manager.plan import deployment_ref, proposal
from manager.state import Grant
from sdk.contract import Refusal, compact, digest, label, loads, require


HINTS = {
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
    "source_or_slot_required": "当前身份没有可用的应用来源和运行位置组合。",
    "select_source_or_slot": "存在多个来源或部署位置，请先明确目标。",
    "deployment_review_required": "已有部署无法直接复用，请先检查其归属和健康状态。",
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


def _source(catalog, env, entry):
    # A public catalog can describe a repository, never declare its own identity
    # official or substitute arbitrary code for a site-approved slot.
    binding = env.get("store_bindings", {}).get(entry.get("key"))
    if binding:
        return label(binding)
    require(entry.get("official") is True and entry.get("source", {}).get("official") == entry["id"],
            "store_binding_required")
    matches = [k for k, source in catalog.sources.items() if source.get("official") == entry["id"]]
    active = [k for k in matches if catalog.sources[k]["registered"]]
    matches = active or matches
    require(len(matches) == 1, "select_source_or_slot" if matches else "source_or_slot_required")
    return matches[0]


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


def _apps(db, site, grant, environment, entries, mode):
    if not entries:
        return []
    env = site["environments"][environment]
    catalog = Catalog(db, site, grant)
    output, apps = [], {}
    for entry in entries:
        step = dict(id=entry["id"], name=entry["name"], kind="app", state="blocked")
        output.append(step)
        try:
            source = _source(catalog, env, entry)
            require(source in catalog.sources, "source_or_slot_required")
            app = catalog.sources[source]["project"]
            require(app not in apps, "store_binding_conflict")
            step.update(source=source, application=app)
            choices = [s for s in catalog.by_app[app] if s["source"] == source]
            require(len(choices) == 1, "source_binding_conflict")
            catalog.by_app[app] = choices
            active = [d for d in catalog.deps.values()
                      if d["project"] == app and d["environment"] == environment]
            require(len(active) <= 1, "select_source_or_slot")
            if active:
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
                       if c[0].get("source") == source]
            require(len(options) == 1, "select_source_or_slot" if options else "source_or_slot_required")
            _pin_change(catalog, environment, step, options[0], mode)
            if not active:
                apps[app] = step
        except Refusal as exc:
            step.update(code=exc.code)

    # Reuse ordinary suite planning: resources, contract roles, migrations and
    # release compatibility must not acquire a parallel set of store rules.
    if apps:
        ordered = assembly._suite(catalog, environment, env, "store", "store", list(apps))["items"]
        output = [row for row in output if row is not apps.get(row.get("application"))]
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
            output.append(step)
    return output


def preview(db, actor, item, items, environment, node=None, *, allow_partial=False, mode="install"):
    require(type(allow_partial) is bool and mode in ("install", "update", "repair"), "invalid_input")
    site = db.site()
    grant = Grant(site, actor)
    for action in ("status", "discover", "preflight"):
        grant.check(action, dict(environment=label(environment)))
    env = site["environments"].get(environment)
    require(env is not None and not env.get("offline") and not env.get("taken_over"), "environment_offline")
    apps, caps = _flatten(item, items)
    steps = _capabilities(env, grant, environment, node, caps)
    steps.extend(_apps(db, site, grant, environment, apps, mode))
    require(steps, "invalid_store_item")
    blocked = [s for s in steps if s["state"] == "blocked"]
    pending = [s for s in steps if s["state"] in ("install", "waiting")]
    if blocked:
        for row in blocked:
            code = row["code"]
            row["hint"] = HINTS.get(code) or interaction.HINT.get(code) or "需要核对组件的安装条件。"
        if not allow_partial or not pending:
            return dict(state="blocked", steps=steps, code=blocked[0]["code"], hint=blocked[0]["hint"])
        for row in blocked:
            row.update(state="skipped")
    return dict(state="ready" if pending else "no_change", steps=steps)


def _publish(db, actor, environment, step, key):
    # Atomically bind the child operation to the store step. A crash after
    # acceptance but before the outer progress update must re-open the same op.
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        child = db.get("store_child", key, False)
        if not child:
            require(not step.get("operation_id"), "stale_plan")
            plan = interaction.prepare(db, site, grant, dict(ref=step["_choice"], revision=step["revision"]))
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
    caps = {}
    for step in steps:
        if step["state"] == "skipped":
            continue
        if step["kind"] == "capability":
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
            key = digest([str(db.site_id), actor, request_id, environment, current["kind"], current["id"]])
            if current["kind"] == "capability":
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
        return dict(status=status, code=exc.code, steps=steps)
