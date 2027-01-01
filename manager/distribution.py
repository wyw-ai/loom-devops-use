"""Release software to a Registry independently from deployments and device operations."""

import re
import socket

from manager import package_versions
from manager.state import Grant, now
from sdk.contract import Refusal, compact, digest, fields, label, loads, new, require

PLAN = "dist-plan-"
OP = "dist-op-"
OPTION = "dist-ref-"
TERMINAL = {"succeeded", "failed"}


def handles(action, args):
    return (
        action in ("inspect", "history")
        and args.get("view") == "distribution"
        or action == "options"
        and args.get("target") == "registry"
        and args.get("intent") in ("distribute", "withdraw")
        or action == "preview"
        and str(args.get("ref")).startswith(OPTION)
        or action in ("apply", "get_operation", "diagnose")
        and (str(args.get("plan_ref")).startswith(PLAN) or str(args.get("operation_id")).startswith(OP))
    )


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


def remote(cfg, action, *, archive=None, **params):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(90 if action == "plan" or archive is not None else 15)
            sock.connect(cfg["socket"])
            sock.sendall((compact(dict(action=action, **params)) + "\n").encode())
            if archive is not None:
                sock.sendall(archive)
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
        "bundle/" + name in cfg["packages"] for name in row.get("dependents", [])
    )


def permitted(cfg, row):
    return all(row.get(k) == v for k, v in cfg.get("pin", {}).items())


def matches(args, row):
    return (
        all(
            k not in args or args[k] == row[field]
            for k, field in (
                ("application", "application"),
                ("package_kind", "kind"),
                ("registry", "registry"),
            )
        )
        and args.get("query", "").casefold() in (row["application"] + " " + row["registry"]).casefold()
    )


def page(rows, args, **data):
    limit = args.get("limit", 20)
    cursor = args.get("cursor", "0")
    require(
        type(limit) is int
        and 1 <= limit <= 50
        and isinstance(cursor, str)
        and cursor.isdigit()
        and len(cursor) <= 8,
        "invalid_input",
    )
    start = int(cursor)
    data["items"] = rows[start : start + limit]
    if start + limit < len(rows):
        data["cursor"] = str(start + limit)
    return data


def directory(db, site, grant, args, action, *, lookup=None):
    fields(
        args,
        "intent target" if action == "options" else "view",
        "registry application package_kind query limit cursor area release_id",
    )
    require(grant.has("actions", "distribution_read"), "denied")
    if action == "options":
        require(
            args["target"] == "registry" and args["intent"] in ("distribute", "withdraw"), "invalid_input"
        )
        if args["intent"] == "withdraw" and not lookup:
            require(args.get("release_id"), "release_required",
                    hint="先 inspect(view=releases, application=包名)，用 recommended=true 的 release_id。")
    if "release_id" in args:
        label(args["release_id"])
    require(isinstance(args.get("query", ""), str), "invalid_input")
    configs = scope(site, grant)
    if "registry" in args:
        rid = label(args["registry"])
        require(rid in configs, "denied")
        configs = {rid: configs[rid]}
    registries = [dict(registry=k, title=v.get("title", k)) for k, v in configs.items()]
    if action == "history":
        from manager import registry_build

        rows = [
            record
            for record in db.all("distribution_operation").values()
            if record["registry"] in configs
            and any(matches(args, dict(r, registry=record["registry"])) for r in record["items"])
            and all(identity(r) in configs[record["registry"]]["packages"] for r in record["items"])
        ]
        rows.extend(
            record for record in db.all("registry_build_operation").values()
            if registry_build.visible(configs.get(record["registry"]), record) and matches(args, record)
        )
        rows.sort(key=lambda row: row["created"], reverse=True)
        result = page(rows, args)
        for i, row in enumerate(result["items"]):
            if row["status"] in TERMINAL:
                continue
            try:
                refresh = registry_build.command if row["intent"] == "build" else command
                result["items"][i] = refresh(
                    db, grant.actor, "get_operation", dict(operation_id=row["operation_id"])
                )
            except Refusal as exc:
                result["items"][i] = dict(row, refresh_error=exc.code)
        return result
    rows, choices = [], []
    waiting = set()
    for rid, cfg in configs.items():
        if lookup and not lookup.startswith(OPTION + digest(rid)[:16]):
            continue
        if "application" in args and not any(
            p.split("/", 1)[1] == args["application"] for p in cfg["packages"]
        ):
            continue
        catalog = remote(cfg, "inventory")
        require("withdrawals" in catalog, "distribution_unavailable")
        withdrawals = (
            {} if "pin" in cfg else {package_versions.release_id(rid, x): x for x in catalog["withdrawals"]}
        )
        for row in catalog["items"]:
            row = dict(row, registry=rid)
            if "version" in row:
                row["release_id"] = package_versions.release_id(rid, row)
                row["device_selector"] = ("bundle:" if row["kind"] == "bundle" else "") + row["application"]
                row["can_withdraw"] = row["release_id"] in withdrawals and allowed(grant)
            if "candidate" in row:
                row["candidate"] = dict(
                    row["candidate"], release_id=package_versions.release_id(rid, row["candidate"])
                )
            if matches(args, row) and can_view(cfg, row):
                rows.append(row)
                waiting.update(row.get("missing_platforms", []))
        withdrawing = args.get("intent") == "withdraw"
        for item in withdrawals.values() if withdrawing else catalog["choices"]:
            item = dict(
                item, registry=rid, target="registry", release_id=package_versions.release_id(rid, item)
            )
            if "release_id" in args and args["release_id"] != item["release_id"]:
                continue
            if not matches(args, item) or not can_view(cfg, item) or not permitted(cfg, item):
                continue
            # A candidate is identified by the full platform set and current dependencies.
            if withdrawing:
                item.update(title="撤回推荐并回退至 " + item["previous_version"], intent="withdraw")
            else:
                item.update(title="发布到 " + cfg.get("title", rid), intent="distribute")
            item["ref"] = (
                OPTION + digest(rid)[:16] + ("w" if withdrawing else "d") + digest([grant.actor, cfg, item])
            )
            if not lookup or item["ref"] == lookup:
                choices.append(item)
    if action == "options":
        if args["intent"] == "withdraw":
            return page(
                choices,
                args,
                next="preview" if choices else "inspect",
                hint="核对各平台的回退目标。已安装版本和已发布的包保持不变。"
                if choices
                else "当前没有平台齐全、可回退的已发布版本。",
            )
        if not choices and waiting:
            return page(
                [],
                args,
                missing_platforms=sorted(waiting),
                next="inspect",
                hint="仍在等待同一次构建的 " + "、".join(sorted(waiting)) + " 制品。到齐后再预览。",
            )
        return page(
            choices,
            args,
            next="preview" if choices else "options",
            hint="用 ref 预览本次上架及依赖变化，设备保持原版本。"
            if choices
            else "当前没有匹配的已签收新版。可用 options(intent=build,target=registry,application=包名) 从源码构建候选，再单独预览上架。",
        )
    return page(rows, args, registries=registries, can_publish=allowed(grant),
                hint="源码构建选 build，候选上架选 distribute。回退推荐选 withdraw，均用 target=registry。"
                     "先查 inspect(view=releases, application=包名) 的 recommended 和 release_id。"
                     "设备更新请在 RA 对目标设备用 device_apps 检查 device_selector，套件内组件随 Bundle 更新。")


def proposal(db, site, grant, args):
    fields(args, "ref")
    label(args["ref"])
    cfgs = scope(site, grant)
    ref_parts = re.fullmatch(OPTION + r"[a-f0-9]{16}([wd])[a-f0-9]{64}", args["ref"])
    require(ref_parts, "stale_option")
    intent = "withdraw" if ref_parts[1] == "w" else "distribute"
    opts = dict(intent=intent, target="registry", limit=50)
    result = directory(db, site, grant, opts, "options", lookup=args["ref"])
    item = next((i for i in result["items"] if i["ref"] == args["ref"]), None)
    require(item, "stale_option")
    rid = item["registry"]
    cfg = cfgs[rid]
    summary = remote(cfg, "plan", key=item["key"])
    require(
        summary["key"] == item["key"]
        and summary["items"]
        and permitted(cfg, summary)
        and summary.get("intent", "distribute") == item["intent"]
        and all(item[k] == summary[k] for k in ("application", "kind", "version", "commit", "publisher"))
        and all(identity(r) in cfg["packages"] for r in summary["items"]),
        "denied",
    )
    summary = dict(summary, intent=item["intent"], release_id=item["release_id"], target="registry")
    ref = new("dist-plan")
    plan = dict(
        actor=grant.actor,
        registry=rid,
        policy=digest(cfg),
        expires=now() + 300000,
        operation_id=new("dist-op"),
        plan_ref=ref,
        summary=summary,
    )
    with db.atomic():
        db.put("distribution_plan", ref, plan)
    return dict(
        summary,
        state="ready",
        registry=rid,
        plan_ref=ref,
        expires_in_seconds=300,
        approval="approved" if allowed(grant) else "required",
        next="apply" if allowed(grant) else "await_approval",
        hint="只回退本次推荐。不会撤销已发布的包或更改设备。"
        if item["intent"] == "withdraw"
        else "确认的是整批上架，包含列出的关联 Bundle。不会安装、升级或重启设备。",
    )


def command(db, actor, action, args):
    writing = action == "apply"
    if writing:
        fields(args, "plan_ref confirm")
        require(args["confirm"] is True, "confirmation_required")
    else:
        fields(args, "", "plan_ref operation_id")
        require(len(args) == 1, "bad_reference")
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        if "plan_ref" in args:
            plan = db.get("distribution_plan", label(args["plan_ref"]))
            oid = plan["operation_id"]
        else:
            oid = label(args["operation_id"])
            row = db.get("distribution_operation", oid)
            plan = db.get("distribution_plan", row["plan_ref"])
        rid = plan["registry"]
        cfg = scope(site, grant).get(rid)
        require(cfg and all(identity(r) in cfg["packages"] for r in plan["summary"]["items"]), "denied")
        if writing:
            require(plan["actor"] == actor and allowed(grant) and permitted(cfg, plan["summary"]), "denied")
        row = db.get("distribution_operation", oid, False)
        if row and row["status"] in TERMINAL:
            return row
        if writing:
            require(digest(cfg) == plan["policy"], "stale_plan")
        if not row:
            require(writing, "not_accepted")
            require(plan["expires"] >= now(), "plan_expired")
            row = dict(
                plan["summary"],
                registry=rid,
                operation_id=oid,
                action=plan["summary"]["intent"],
                plan_ref=plan["plan_ref"],
                created=now(),
                status="queued",
            )
            db.put("distribution_operation", oid, row)
    result = remote(
        cfg,
        "submit" if writing else "status",
        operation_id=oid,
        key=row["key"],
        fingerprint=row["fingerprint"],
        expires=plan["expires"],
    )
    with db.atomic():
        current = db.get("distribution_operation", oid)
        if current["status"] in TERMINAL:
            return current
        coords = (
            "application",
            "kind",
            "version",
            "publisher",
            "platform",
            "arch",
            "sha256",
            "size_bytes",
            "commit",
            "packages",
        )
        require(
            result["status"] in TERMINAL | {"queued", "running", "unknown"}
            and len(result["items"]) == len(current["items"])
            and all(
                r.get(k) == old.get(k) for r, old in zip(result["items"], current["items"]) for k in coords
            ),
            "receipt_mismatch",
        )
        if result["status"] == "succeeded" and current["action"] == "distribute":
            require(
                all(package_versions.receipt_matches(r) for r in result["items"])
                and len({r["receipt"]["source"] for r in result["items"]}) == 1,
                "receipt_mismatch",
            )
        current.update({k: result[k] for k in ("status", "items", "code") if k in result})
        if current["status"] in TERMINAL:
            current["finished"] = now()
            package_versions.record(db, current)
            current["next"] = "inspect"
            current["hint"] = "回查 inspect(view=distribution,application=包名)。分发不影响设备。"
        else:
            current.update(next="get_operation", hint="按 operation_id 复查原操作，请勿另建计划。")
        db.put("distribution_operation", oid, current)
        return current


def interact(db, actor, action, args):
    # Even a preview can materialize new files in the publisher's private spool.
    if action in ("preview", "apply"):
        require(db.get("migration", package_versions.MIGRATION, False), "migration_in_progress")
    if action in ("apply", "get_operation", "diagnose"):
        return command(db, actor, action, args)
    site = db.site()
    grant = Grant(site, actor)
    if action == "preview":
        return proposal(db, site, grant, args)
    return directory(db, site, grant, args, action)
