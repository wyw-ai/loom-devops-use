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


def _waiting(catalog, env, environment, choices, requested, inputs, spec, projected):
    """Resolve only missing requirements against potential slots, never the live journal."""
    from manager import resources
    db, grant = catalog.db, catalog.grant
    consumer = dict(project=inputs["project"], environment=environment, name=inputs["name"],
                    deployment=deployment_ref(environment, inputs["name"]), bindings={})
    members = dict(catalog.deps)
    pending = set()
    for peer in projected:
        require(peer["deployment"] not in members, "stale_option")
        members[peer["deployment"]] = peer
        pending.add(peer["project"])
    while True:
        try:
            # Slot metadata is a projection for ordering only. Each actual publish
            # repeats full resolution after the provider has passed its probes.
            selected, _ = resources.resolve(db, env, members, grant, consumer, spec, inputs.get("bindings", {}))
            require(all(grant.has("modes", item["mode"]) for item in selected.values()), "binding_denied")
            return pending
        except Refusal as exc:
            if exc.code != "missing_resource":
                raise
            failure = exc
        key = failure.details["dependency"]
        need = spec["document"]["dependencies"][key]
        caps = set(spec.get("templates", {}).get(key, {}).get("capabilities", need.get("capabilities", [])))
        if not caps and not need.get("project"):
            break
        candidates = []
        for app, options in choices.items():
            if need.get("project", app) != app or app in pending:
                continue
            for item, action, *_ in options:
                name = item["name"]
                ref = deployment_ref(environment, name)
                if action != "publish" or ref in members:
                    continue
                slot = env["slots"][name]
                peer = dict(project=app, environment=environment, deployment=ref, name=name,
                            capabilities=slot.get("capabilities", []), state="running", health="healthy")
                if need["kind"] == "deployment":
                    matches = caps.issubset(peer["capabilities"])
                elif need.get("allocate"):
                    matches = any(caps.issubset(p["capabilities"]) and
                                  resources._authorized(grant, resources.resource_ref(db, environment, ref, k), peer)
                                  for k, p in slot.get("provides", {}).items())
                else:
                    matches = any(r.get("deployment") == ref and grant.has("resources", k)
                                  and caps.issubset(r.get("capabilities", []))
                                  for k, r in env.get("resources", {}).items())
                if matches:
                    candidates.append(peer)
        # An explicit suite member takes precedence over an unrequested package.
        candidates = [p for p in candidates if p["project"] in requested] or candidates
        if not candidates:
            break
        require(len(candidates) == 1, "ambiguous_provider", dependency=key, missing=sorted(caps))
        peer = candidates[0]
        pending.add(peer["project"])
        members[peer["deployment"]] = peer
    raise failure


def _suite(catalog, environment, env, key, title, apps, *, selected=None, available=None, bind=None):
    db, grant, site = catalog.db, catalog.grant, catalog.site
    choices, running = defaultdict(list), defaultdict(list)
    for d in catalog.deps.values():
        if d["environment"] == environment and d["project"] in apps:
            running[d["project"]].append(d)
    others = []
    for option in catalog.proposals(dict(intent="launch", environment=environment)):
        item = option[0]
        app = item["application"]
        if item.get("readonly"):
            continue
        if app in apps:
            if not selected or selected.get(app) == item["ref"]:
                choices[app].append(option)
        elif available:
            others.append(option)
    rows, edges = {}, {}
    queue = list(apps)
    for app in queue:
        row = rows[app] = dict(application=app)
        edges[app] = set()
        if running[app] and not (selected and app in selected):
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
        try:
            project = create or catalog.apps[app]
            release = resolve(site, project, inputs["revision"])
            spec = release["spec"]
            if spec.get("missing"):
                row.update(state="blocked", code="deployment_inputs_required",
                           missing=spec["missing"][:12],
                           missing_count=len(spec["missing"]))
                continue
            # Proposal uses the real grants, available capacity, pins, binding
            # choices and runtime checks. Do not persist a preview on inspect.
            grant.check("preflight", inputs)
            cache = {(project["source"], app, project["manifest"], inputs["revision"]): release}
            if create:
                project = proposal(db, site, grant, "save_project", create,
                                   inspection_cache=cache)["bound"]["record"]
            overrides, projected = bind(app, spec) if bind else ({}, [])
            if overrides:
                inputs = dict(inputs, **overrides)
            plan = None
            if not projected:
                try:
                    plan = proposal(db, site, grant, "publish", inputs, project_record=project,
                                    inspection_cache=cache)
                except Refusal as exc:
                    if exc.code != "missing_resource":
                        raise
            if plan is None:
                if others:
                    # A satisfactory ordinary preview needs no dependency search.
                    for extra in available(others):
                        choices[extra[0]["application"]].append(extra)
                    others.clear()
                edges[app] = _waiting(catalog, env, environment, choices, apps, inputs, spec, projected)
                row.update(state="waiting", requires=sorted(edges[app]))
                queue.extend(k for k in row["requires"] if k not in queue)
                continue
            row.update(state="ready", ref=item["ref"], assembly=[
                {k: v for k, v in r.items() if k in ("dependency", "action", "share", "provider_name")}
                for r in plan["effect"]["assembly"]])
        except Refusal as exc:
            row.update(state="blocked", code=exc.code, **{k: v for k, v in exc.details.items()
                       if k in ("dependency", "missing", "share")})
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
