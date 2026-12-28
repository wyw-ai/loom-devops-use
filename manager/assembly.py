"""Read-only, permission-scoped deployment order for a set of applications."""
from collections import defaultdict

from manager.options import Catalog
from manager.plan import deployment_ref, proposal
from providers.runtime import resolve
from sdk.contract import Refusal, fields, label, require


def inspect(db, site, grant, args):
    fields(args, "view", "environment query")
    grant.check("status", {})
    catalog = Catalog(db, site, grant)
    selected = args.get("environment")
    suites = []
    for name, env in site["environments"].items():
        if (selected and name != selected) or not grant.has("environments", name):
            continue
        for key, suite in env.get("suites", {}).items():
            if args.get("query") and args["query"] not in (key, suite.get("title")):
                continue
            apps = [label(a) for a in suite["applications"] if grant.has("projects", a)]
            if apps:
                suites.append(_suite(catalog, name, env, key, suite.get("title", key), apps))
    if not suites:
        return dict(suites=[], next="stop", hint="没有匹配的已授权组合。请确认环境和组合名称，或先在环境中配置组合与来源。")
    ready = any(s["ready"] for s in suites)
    return dict(suites=suites, next="preview" if ready else "stop",
                hint=("按环境逐个 preview 可发布项的 ref，确认后 apply 并等操作成功。每次完成后重新 inspect(view=assembly) 获取下一项。"
                      if ready else "没有可继续发布的应用。请汇总实际运行项，分别说明待处理项和缺少的输入。"))


def _suite(catalog, environment, env, key, title, apps, *, selected=None):
    db, grant, site = catalog.db, catalog.grant, catalog.site
    choices, running = defaultdict(list), defaultdict(list)
    for d in catalog.deps.values():
        if d["environment"] == environment and d["project"] in apps:
            running[d["project"]].append(d)
    for option in catalog.proposals(dict(intent="launch", environment=environment)):
        item = option[0]
        if selected and selected.get(item["application"]) != item["ref"]:
            continue
        if item["application"] in apps and not item.get("readonly"):
            choices[item["application"]].append(option)
    rows, edges, specs = {}, {}, {}
    providers = defaultdict(set)
    by_ref = {}
    for app in apps:
        row = rows[app] = dict(application=app)
        edges[app] = set()
        if running[app]:
            healthy = all(d["state"] == "running" and d.get("health") == "healthy" for d in running[app])
            row.update(state="running" if healthy else "review", replicas=sum(
                d.get("replicas", 1) for d in running[app]))
            continue
        if len(choices[app]) != 1:
            row.update(state="blocked", code="select_source_or_slot" if choices[app] else "source_or_slot_required")
            continue
        item, action, inputs, create = choices[app][0]
        if action != "publish":
            row.update(state="review", code="individual_preview_required")
            continue
        slot = env["slots"][item["name"]]
        ref = deployment_ref(environment, item["name"])
        by_ref[ref] = app
        for cap in slot.get("capabilities", []):
            providers[("deployment", cap)].add(app)
        for offer in slot.get("provides", {}).values():
            for cap in offer["capabilities"]:
                providers[("resource", cap)].add(app)
        try:
            project = create or catalog.apps[app]
            release = resolve(site, project, inputs["revision"])
            spec = release["spec"]
            if spec.get("missing"):
                row.update(state="blocked", code="deployment_inputs_required",
                           missing=spec["missing"][:12],
                           missing_count=len(spec["missing"]))
                continue
            specs[app] = spec["document"].get("dependencies", {})
            # Proposal uses the real grants, available capacity, pins, binding
            # choices and runtime checks. Do not persist a preview on inspect.
            grant.check("preflight", inputs)
            cache = {(project["source"], app, project["manifest"], inputs["revision"]): release}
            if create:
                project = proposal(db, site, grant, "save_project", create,
                                   inspection_cache=cache)["bound"]["record"]
            plan = proposal(db, site, grant, "publish", inputs, project_record=project,
                            inspection_cache=cache)
            row.update(state="ready", ref=item["ref"], assembly=[
                {k: v for k, v in r.items() if k in ("dependency", "action", "share", "provider_name")}
                for r in plan["effect"]["assembly"]])
        except Refusal as exc:
            row.update(state="blocked", code=exc.code, **{k: v for k, v in exc.details.items()
                       if k in ("dependency", "missing", "share")})
    for name, resource in env.get("resources", {}).items():
        owner = by_ref.get(resource.get("deployment"))
        if owner and grant.has("resources", name):
            for cap in resource.get("capabilities", []):
                providers[("resource", cap)].add(owner)
    for app, deps in specs.items():
        row = rows[app]
        if row.get("code") != "missing_resource":
            continue
        for need in deps.values():
            if need.get("project"):
                candidates = {need["project"]} & set(apps)
            elif need.get("capabilities"):
                candidates = set.intersection(*(providers[need["kind"], cap] for cap in need["capabilities"]))
            else:
                continue
            if len(candidates) == 1:
                provider = next(iter(candidates))
                if rows[provider]["state"] != "running":
                    edges[app].add(provider)
        if edges[app]:
            row.update(state="waiting", requires=sorted(edges[app]))
    # Same-level items retain the order chosen by the operator.
    ordered = []
    while edges:
        level = [k for k, deps in edges.items() if not deps.intersection(edges)]
        if not level:
            for k in edges:
                rows[k].update(state="blocked", code="dependency_cycle")
            ordered.extend(edges)
            break
        for k in level:
            ordered.append(k)
            del edges[k]
    result = [rows[k] for k in ordered]
    return dict(suite=key, title=title, environment=environment, items=result,
                ready=sum(item["state"] == "ready" for item in result),
                running=sum(item["state"] == "running" for item in result))
