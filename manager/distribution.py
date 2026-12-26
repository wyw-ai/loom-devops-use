"""Release software to a Registry independently from deployments and device operations."""
import socket

from manager.state import Grant, now
from sdk.contract import compact, digest, fields, label, loads, new, require, Refusal

PLAN = "dist-plan-"
OP = "dist-op-"
OPTION = "dist-ref-"
TERMINAL = {"succeeded", "failed"}


def handles(action, args):
    return (action in ("inspect", "history") and args.get("view") == "distribution"
            or action == "options" and args.get("intent") == "distribute"
            or action == "preview" and str(args.get("ref")).startswith(OPTION)
            or action in ("apply", "get_operation", "diagnose") and (
                str(args.get("plan_ref")).startswith(PLAN) or str(args.get("operation_id")).startswith(OP)))


def scope(site, grant):
    if not grant.has("actions", "distribution_read"):
        return {}
    out = {}
    for rid, cfg in site.get("distributions", {}).items():
        if grant.has("registries", rid):
            packages = sorted(p for p in cfg["packages"] if grant.has("packages", p))
            if packages:
                out[rid] = dict(cfg, packages=packages)
                if not grant.local and "distribution_only" in grant.data:
                    pin = grant.data["distribution_only"].get(rid)
                    if not pin or set(pin) != {"kind", "application", "commit", "version"}:
                        del out[rid]
                        continue
                    out[rid]["pin"] = pin
    return out


def applications(site, grant):
    return sorted({p.split("/", 1)[1] for c in scope(site, grant).values() for p in c["packages"]})


def remote(cfg, action, **params):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(90 if action == "plan" else 15)
            sock.connect(cfg["socket"])
            sock.sendall((compact(dict(action=action, **params)) + "\n").encode())
            with sock.makefile("rb") as stream:
                response = loads(stream.readline(4 << 20))
    except (OSError, ValueError, AttributeError) as error:
        raise Refusal("distribution_unavailable") from error
    require(response.get("ok") is True, response.get("error", "distribution_unavailable"))
    return response["result"]


def identity(row):
    return row["kind"] + "/" + row["application"]


def allowed(grant):
    return grant.has("actions", "distribute") and grant.has("approvals", "distribute")


def can_view(cfg, row):
    return identity(row) in cfg["packages"] and all(
        "bundle/" + name in cfg["packages"] for name in row.get("dependents", []))


def permitted(cfg, row):
    return all(row.get(k) == v for k, v in cfg.get("pin", {}).items())


def matches(args, row):
    return (all(k not in args or args[k] == row[field] for k, field in (
        ("application","application"), ("package_kind","kind"), ("registry","registry")))
        and args.get("query","").casefold() in (row["application"]+" "+row["registry"]).casefold())


def page(rows, args, **data):
    limit = args.get("limit", 20)
    cursor = args.get("cursor", "0")
    require(type(limit) is int and 1 <= limit <= 50 and isinstance(cursor,str)
            and cursor.isdigit() and len(cursor) <= 8, "invalid_input")
    start = int(cursor)
    data["items"] = rows[start:start+limit]
    if start + limit < len(rows):
        data["cursor"] = str(start + limit)
    return data


def directory(db, site, grant, args, action):
    fields(args, "intent" if action=="options" else "view",
           "registry application package_kind query limit cursor area")
    require(grant.has("actions","distribution_read"),"denied")
    require(isinstance(args.get("query",""), str), "invalid_input")
    configs = scope(site, grant)
    if "registry" in args:
        rid = label(args["registry"])
        require(rid in configs, "denied")
        configs = {rid:configs[rid]}
    registries = [dict(registry=k,title=v.get("title",k)) for k,v in configs.items()]
    if action == "history":
        rows = [record for record in db.all("distribution_operation").values()
                if record["registry"] in configs
                and any(matches(args,dict(r,registry=record["registry"])) for r in record["items"])
                and all(identity(r) in configs[record["registry"]]["packages"] for r in record["items"])]
        result = page(rows,args)
        for i,row in enumerate(result["items"]):
            if row["status"] in TERMINAL:
                continue
            try:
                result["items"][i] = command(db,grant.actor,"get_operation",dict(operation_id=row["operation_id"]))
            except Refusal as exc:
                result["items"][i] = dict(row, refresh_error=exc.code)
        return result
    rows, choices = [], []
    waiting = set()
    for rid,cfg in configs.items():
        if "application" in args and not any(p.split("/",1)[1]==args["application"] for p in cfg["packages"]):
            continue
        catalog = remote(cfg, "inventory")
        for row in catalog["items"]:
            row = dict(row, registry=rid)
            if matches(args,row) and can_view(cfg,row):
                rows.append(row)
                waiting.update(row.get("missing_platforms",[]))
        for item in catalog["choices"]:
            item = dict(item, registry=rid)
            if not matches(args,item) or not can_view(cfg,item) or not permitted(cfg,item):
                continue
            # A candidate is identified by the full platform set and current dependencies.
            item.update(title="发布到 "+cfg.get("title",rid),intent="distribute")
            item["ref"] = OPTION + digest([grant.actor,cfg,item])
            choices.append(item)
    if action=="options":
        if not choices and waiting:
            return page([],args,missing_platforms=sorted(waiting),next="inspect",
                        hint="仍在等待同一次构建的 "+ "、".join(sorted(waiting))+" 制品。到齐后再预览。")
        return page(choices,args,next="preview" if choices else "inspect",
                    hint="用 ref 预览本次上架及依赖变化，设备保持原版本。" if choices else
                         "当前没有匹配的已签收新版。用 inspect(view=distribution) 核对仓库和包名。")
    return page(rows,args,registries=registries,can_publish=allowed(grant))


def proposal(db, site, grant, args):
    fields(args,"ref")
    label(args["ref"])
    cfgs = scope(site,grant)
    opts = dict(intent="distribute",limit=50)
    while True:
        result = directory(db,site,grant,opts,"options")
        item = next((i for i in result["items"] if i["ref"]==args["ref"]),None)
        if item: break
        require(result.get("cursor"),"stale_option")
        opts["cursor"] = result["cursor"]
    rid = item["registry"]
    cfg = cfgs[rid]
    summary = remote(cfg, "plan", key=item["key"])
    require(summary["key"]==item["key"] and summary["items"] and permitted(cfg,summary)
            and all(item[k]==summary[k] for k in ("application","kind","version","commit"))
            and all(identity(r) in cfg["packages"] for r in summary["items"]), "denied")
    ref = new("dist-plan")
    plan = dict(actor=grant.actor, registry=rid, policy=digest(cfg), expires=now()+300000,
                operation_id=new("dist-op"), plan_ref=ref, summary=summary)
    with db.atomic():
        db.put("distribution_plan",ref,plan)
    return dict(summary,state="ready",registry=rid,plan_ref=ref,expires_in_seconds=300,
                approval="approved" if allowed(grant) else "required",
                next="apply" if allowed(grant) else "await_approval",
                hint="确认的是整批上架，包含列出的关联 Bundle。不会安装、升级或重启设备。")


def command(db, actor, action, args):
    writing = action=="apply"
    if writing:
        fields(args,"plan_ref confirm")
        require(args["confirm"] is True,"confirmation_required")
    else:
        fields(args,"","plan_ref operation_id")
        require(len(args)==1,"bad_reference")
    with db.atomic():
        site = db.site()
        grant = Grant(site,actor)
        if "plan_ref" in args:
            plan = db.get("distribution_plan",label(args["plan_ref"]))
            oid = plan["operation_id"]
        else:
            oid = label(args["operation_id"])
            row = db.get("distribution_operation",oid)
            plan = db.get("distribution_plan",row["plan_ref"])
        rid = plan["registry"]
        cfg = scope(site,grant).get(rid)
        require(cfg and all(identity(r) in cfg["packages"] for r in plan["summary"]["items"]), "denied")
        if writing:
            require(plan["actor"]==actor and allowed(grant) and permitted(cfg,plan["summary"]),"denied")
        row = db.get("distribution_operation",oid,False)
        if row and row["status"] in TERMINAL:
            return row
        if writing:
            require(digest(cfg)==plan["policy"],"stale_plan")
        if not row:
            require(writing,"not_accepted")
            require(plan["expires"]>=now(),"plan_expired")
            row = dict(plan["summary"],registry=rid,operation_id=oid,action="distribute",
                       plan_ref=plan["plan_ref"],created=now(),status="queued")
            db.put("distribution_operation",oid,row)
    result = remote(cfg, "submit" if writing else "status", operation_id=oid,
                    key=row["key"], fingerprint=row["fingerprint"], expires=plan["expires"])
    with db.atomic():
        current = db.get("distribution_operation",oid)
        if current["status"] in TERMINAL:
            return current
        require(result["status"] in TERMINAL | {"queued","running","unknown"} and
                [r["sha256"] for r in result["items"]]==[r["sha256"] for r in current["items"]],
                "receipt_mismatch")
        current.update(result)
        if current["status"] in TERMINAL:
            current["finished"] = now()
            current["next"] = "inspect"
            current["hint"] = "回查 inspect(view=distribution,application=包名)。分发不影响设备。"
        else:
            current.update(next="get_operation",hint="按 operation_id 复查原操作，请勿另建计划。")
        db.put("distribution_operation",oid,current)
        return current


def interact(db,actor,action,args):
    if action in ("apply","get_operation","diagnose"):
        return command(db,actor,action,args)
    site = db.site()
    grant = Grant(site,actor)
    if action == "preview":
        return proposal(db,site,grant,args)
    return directory(db, site, grant, args, action)
