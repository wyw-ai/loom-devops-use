"""Link OI gateway instances without implicitly assuming ownership of their resources."""
from concurrent.futures import ThreadPoolExecutor
from manager.state import Grant, now, page
from providers import edge_oi
from sdk.contract import Refusal, digest, fields, label, new, require
from sdk.generate import INTENTS

TASKS = {
    "gateway_attach": "关联已有网关。resources 传 [] 只关联，接管时仅从 adoptable 选择资源键。",
    "gateway_adopt": "只接管所选配置。resources 从 adoptable 原样选择，不改变转发。",
    "gateway_release": "归还所选配置。resources 从 releasable 原样选择，保留运行配置。",
    "gateway_detach": "解除关联并归还本站接管的资源，保留运行配置。changes 传空对象。",
}
HINT = {
    "gateway_offline": "先核对 OI 授权和网关在线状态，离线时保留现有归属。",
    "gateway_drift": "现场配置或归属发生变化。请重新核对实例与选中范围。",
    "ownership_conflict": "所选项受保护、已有其他归属或不在授权范围内。请重新查候选。",
    "stale_option": "候选已经变化，请重新查询网关再预览。",
    "invalid_input": "按候选填写 changes.resources，原样传入资源键数组。",
}


def _key(row):
    return row["kind"] + "/" + row["id"]


def _allowed(grant, name, cfg):
    return ((grant.has("gateways", name) or grant.has("edges", name)
             or grant.actor in cfg.get("readers", []))
            and all(grant.has("environments", e) for e in cfg.get("environments", [])))


def _check(grant, name, cfg):
    grant.check("status", {})
    require(_allowed(grant, name, cfg), "denied")
    grant.approved("manage_network", {})
    require(grant.has("gateways", name) or grant.has("edges", name), "denied")


def _call(conf, name, action, args, catalog=None):
    result = edge_oi.invoke(conf, name, action, args, catalog=catalog)
    require(isinstance(result, dict), "gateway_offline")
    if result.get("state") == "blocked":
        raise Refusal(result["code"] if result.get("code") in HINT else "gateway_drift",
                      rejected=True)
    return result


def _view(conf, name, cfg, linked, manage, catalog):
    stub = dict(gateway=name, host=cfg["host"], roles=cfg.get("roles", []),
                environments=cfg.get("environments", []), status="offline",
                linked=bool(linked), editable=False, revision=None, resources=[],
                adoptable=[], releasable=[], history=[])
    if not any(r["gateway"] == name and r["instance_ref"] == cfg["instance_ref"] and r["ready"] for r in catalog):
        return stub
    try:
        data = _call(conf, name, "inspect", {}, catalog)
        require(data["gateway"] == name and data["owner"] == cfg.get("owner","devops"),
                "gateway_drift")
        mine = {_key(r) for r in data["resources"] if r["owner"] == data["owner"]}
        owned = set(linked.get("resources", []))
        drift = (bool(owned - mine) or bool(data.get("pending"))
                 or bool(owned.intersection(data.get("drift", [])))
                 or bool(linked and linked["instance_ref"] != cfg["instance_ref"]))
        stub.update(status="drift" if drift else "online", owner=data["owner"],
                    revision=data["revision"], managed_count=len(mine & owned),
                    resource_count=len(data["resources"]))
        if manage:
            choices = _call(conf, name, "options", {"intent":"adopt"}, catalog)
            require(choices["revision"] == data["revision"] and
                    choices["fingerprint"] == data["fingerprint"], "gateway_drift")
            stub.update(resources=data["resources"], history=[dict(r, at=r.get("timestamp",0)*1000) for r in data.get("history", [])[:20]],
                        editable=True, fingerprint=data["fingerprint"], drift=data.get("drift", []),
                        adoptable=sorted(_key(r) for r in choices["items"]),
                        releasable=sorted(mine & owned))
        return stub
    except (Refusal, OSError, ValueError, KeyError, TypeError):
        return dict(stub, status="offline", editable=False)


def inventory(db, site, grant, scope=None, *, detailed=True):
    scope = scope or {}
    output = dict(gateways=[], available_gateways=[])
    conf = site.get("edge_oi")
    if not conf or not grant.has("actions", "status"):
        return output
    if any(k in scope for k in ("application", "deployment")):
        return output
    tasks = []
    for name, cfg in conf["gateways"].items():
        if not _allowed(grant, name, cfg):
            continue
        if scope.get("environment") and scope["environment"] not in cfg.get("environments",[]):
            continue
        if scope.get("query") and scope["query"].casefold() not in (name+" "+cfg["host"]).casefold():
            continue
        saved = db.get("gateway_binding", name, False) or {}
        if not saved.get("linked"):
            saved = {}
        try:
            _check(grant, name, cfg)
            manage = True
        except Refusal:
            manage = False
        if saved or manage:
            tasks.append((name,cfg,saved,manage and detailed))
    if not tasks:
        return output
    try:
        catalog = edge_oi.discover(conf)
    except (Refusal, OSError, ValueError, KeyError, TypeError):
        catalog = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [(bool(linked),pool.submit(_view,conf,name,cfg,linked,manage,catalog)) for name,cfg,linked,manage in tasks]
        for linked, job in jobs:
            output["gateways" if linked else "available_gateways"].append(job.result())
    return output


def candidates(db,site,grant,kind):
    bucket = "available_gateways" if kind=="gateway_attach" else "gateways"
    for info in inventory(db,site,grant)[bucket]:
        name = info["gateway"]
        linked=db.get("gateway_binding",name,False) or {}
        if linked.get("linked") and linked["instance_ref"]!=site["edge_oi"]["gateways"][name]["instance_ref"]:
            continue
        if not info["editable"] or (info["status"]=="drift" and kind not in ("gateway_release","gateway_detach")):
            continue
        keys = info["adoptable"] if kind in ("gateway_attach","gateway_adopt") else info["releasable"]
        if kind in ("gateway_adopt","gateway_release") and not keys:
            continue
        stamp = digest([grant.actor, kind, site["edge_oi"], name, info["revision"],
                        info["fingerprint"], keys, info["linked"]])
        yield dict(ref="gw-"+kind+"-"+stamp, intent=kind, title=INTENTS[kind],
                   gateway=name,host=info["host"],roles=info["roles"],revision=info["revision"],
                   environments=info["environments"], parameter="changes",
                   required=[] if kind=="gateway_detach" else ["resources"], optional=[],
                   adoptable=info["adoptable"], releasable=info["releasable"], hint=TASKS[kind])


def options(db,actor,args):
    fields(args,"intent","area query environment cursor limit")
    require(args.get("area","network")=="network","invalid_intent")
    query = args.get("query","")
    require(isinstance(query,str) and len(query)<=255 and
            type(args.get("limit",10)) is int and 1 <= args.get("limit",10) <= 50)
    if "cursor" in args:
        label(args["cursor"])
    site = db.site()
    grant = Grant(site,actor)
    grant.check("manage_network",{})
    rows = [r for r in candidates(db,site,grant,args["intent"])
            if query.casefold() in (r["gateway"]+" "+r["host"]).casefold() and
            ("environment" not in args or args["environment"] in r["environments"])]
    return dict(page(rows,actor,args),total=len(rows),state="ready" if rows else "no_match",
                hint=TASKS[args["intent"]] if rows else "没有可操作的网关。先查 inspect(view=network) 确认关联、授权和在线状态。")


def preview(db,actor,args):
    fields(args,"ref changes")
    kind = args["ref"].split("-")[1]
    require(kind in TASKS,"stale_option")
    site = db.site()
    conf = site.get("edge_oi",{})
    item = next((r for r in candidates(db,site,Grant(site,actor),kind) if r["ref"]==args["ref"]),None)
    require(item,"stale_option")
    name = item["gateway"]
    binding = db.get("gateway_binding",name,False) or {}
    fields(args["changes"],"" if kind=="gateway_detach" else "resources")
    release = kind in ("gateway_detach","gateway_release")
    keys = args["changes"].get("resources",binding.get("resources",[]))
    require(type(keys) is list and all(isinstance(k,str) for k in keys) and
            len(set(keys))==len(keys) and (keys or kind in ("gateway_attach","gateway_detach")))
    require(set(keys)<=set(item["releasable" if release else "adoptable"]),"ownership_conflict")
    remote = None
    if keys:
        selected = [dict(zip(("kind","id"),k.split("/",1))) for k in keys]
        result = _call(conf,name,"preview",dict(intent="release" if release else "adopt",
                       resources=selected,revision=item["revision"]))
        require(result.get("gateway")==name and result.get("owner")==conf["gateways"][name].get("owner","devops")
                and result.get("state")=="ready" and not result.get("configuration_changed",True)
                and {r["resource"] for r in result["changes"]}==set(keys),"gateway_drift")
        remote = result["plan_ref"]
    ref = new("gw")
    record = dict(actor=actor,action=kind,gateway=name,plan_ref=ref,remote=remote,
                  resources=keys,expires_at=now()+240000,site=digest(conf),
                  binding=digest(binding),revision=item["revision"])
    db.put("plan",ref,record)
    return dict(state="ready",approval="approved",title=INTENTS[kind],intent=kind,
                plan_ref=ref,target=dict(gateway=name),expires_in_seconds=240,
                effects=dict(resources=keys,traffic_changed=False),affected_routes=[],
                changes=dict(gateway=name,resources=keys),hint=TASKS[kind])


def apply(db,actor,args):
    """Never hold the site-wide PG writer lock while calling another host."""
    fields(args, "plan_ref confirm")
    require(args.get("confirm") is True)
    ref = args["plan_ref"]
    with db.atomic():
        plan = db.get("plan",ref)
        site = db.site()
        conf = site.get("edge_oi",{})
        name = plan["gateway"]
        require(plan["actor"]==actor and name in conf.get("gateways",{}),"denied")
        cfg = conf["gateways"][name]
        grant = Grant(site,actor)
        _check(grant,name,cfg)
        grant.check("get_operation",{})
        if plan.get("operation_id"):
            return db.get("operation",plan["operation_id"])
        require(plan["site"]==digest(conf),"stale_plan")
        pending = db.get("gateway_claim",name,False) or {}
        require(not pending or pending.get("ref")==ref,"busy")
        require(pending or plan["expires_at"]>=now(),"plan_expired")
        require(pending or not db.pending(), "busy")
        require(digest(db.get("gateway_binding",name,False) or {})==plan["binding"],"stale_plan")
        db.put("gateway_claim",name,dict(ref=ref))
    try:
        if plan["remote"]:
            receipt = _call(conf,name,"apply",dict(plan_ref=plan["remote"],confirm=True))
            revision = receipt.get("revision")
            require(receipt.get("gateway")==name and receipt.get("configuration_changed") is not True,
                    "gateway_drift")
        else:
            info = _call(conf,name,"inspect",{})
            receipt = dict(status="succeeded" if info["gateway"]==name and info["revision"]==plan["revision"]
                           else "failed")
            revision = info["revision"]
    except Refusal as exc:
        if exc.details.get("rejected") or not plan["remote"] or (not pending and exc.code in
                {"edge_oi_offline","edge_oi_denied","edge_oi_changed","edge_oi_unavailable",
                 "invalid_edge_oi","invalid_edge_oi_grant","unknown_gateway"}):
            with db.atomic():
                if db.get("gateway_claim",name,False)==dict(ref=ref):
                    db.put("gateway_claim",name,{})
        # A transport failure after submission is ambiguous. Only replay the same
        # durable edge-use plan. Never substitute a fresh plan or another owner.
        raise
    with db.atomic():
        saved = db.get("plan",ref)
        if saved.get("operation_id"):
            return db.get("operation",saved["operation_id"])
        require(db.get("gateway_claim",name)["ref"]==ref,"stale_plan")
        require(receipt.get("status") in ("succeeded","failed"),"gateway_offline")
        action = plan["action"]
        if receipt["status"]=="succeeded":
            old = db.get("gateway_binding",name,False) or {}
            keys = set(old.get("resources",[]))
            if action in ("gateway_attach","gateway_adopt"):
                keys.update(plan["resources"])
            else:
                keys.difference_update(plan["resources"])
            db.put("gateway_binding",name,dict(gateway=name,linked=action!="gateway_detach",
                     instance_ref=cfg["instance_ref"],resources=sorted(keys),revision=revision))
        op = new("op")
        record = dict(actor=actor,operation_id=op,plan_ref=ref,action=action,
                      status=receipt["status"],gateway=name,revision=revision,
                      created=now(),finished=now(),remote_operation=receipt.get("operation_id"),
                      steps=[dict(at=now(),step="gateway_"+receipt["status"])],
                      changes=dict(gateway=name,resources=plan["resources"]),traffic_changed=False)
        db.put("gateway_claim",name,{})
        db.put("plan",ref,dict(plan,operation_id=op))
        db.put("operation",op,record)
        return record


def check_routes(db, site, domains):
    """Gate the existing release writer on explicit resource delegation, also at execute time."""
    for name, cfg in site.get("edge_oi",{}).get("gateways",{}).items():
        guards = cfg.get("route_owners", {})
        keys = {guards[d] for d in domains if d in guards}
        if not keys:
            continue
        binding = db.get("gateway_binding", name, False) or {}
        require(binding.get("linked") and binding.get("instance_ref")==cfg["instance_ref"]
                and keys.issubset(binding["resources"])
                and not db.get("gateway_claim",name,False), "gateway_scope_required")
