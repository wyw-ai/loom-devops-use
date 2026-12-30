"""Build targets, receipts and file publication shared by the console and OI."""
import re
from urllib.parse import urlsplit

from manager import machine, sources
from manager.state import Grant, now, page
from providers import build_oi
from sdk.contract import Refusal, check, digest, fields, label, new, require

SHARE = ("distribute", "withdraw")
TASKS = ("build", *SHARE)
HINT = {
    "no_build_node": "未发现匹配的构建节点。请检查 build-use 的授权、平台、工具链和配方。",
    "build_node_busy": "匹配节点正在构建。稍后重新预览或选择其他匹配节点。",
    "build_origin_required": "请先绑定可验证的仓库与提交。构建机需要同一仓库和获准的提交。",
    "stale_option": "来源或文件状态已变化，请重新选择候选。",
    "build_oi_unavailable": "无法访问构建节点目录。请检查 OIS 连接和授权。",
}


def describe(record, discovery):
    record = {k: v for k, v in record.items() if k not in ("build_targets", "build_only")}
    if discovery and discovery.get("build_targets"):
        record.update(build_targets=discovery["build_targets"], build_only=discovery["build_only"])
    return record


def _pin(origin):
    repository = origin.get("repository", "").removeprefix("https://github.com/").removesuffix(".git")
    commit = origin.get("commit", "")
    require(origin.get("verified") is True and re.fullmatch(r"[\w.-]+/[\w.-]+", repository)
            and re.fullmatch("[0-9a-f]{40}", commit), "build_origin_required")
    return repository, commit


def bind(candidate, args):
    target = args["build_target"]
    definition = candidate["spec"]["document"].get("build", {}).get("targets", {}).get(target)
    require(definition and definition == args["definition"], "stale_option")
    repository, commit = _pin(candidate.get("origin", {}))
    return dict(target=target, definition=definition, node=args["node"],
                repository=repository, commit=commit)


def handles(action, args):
    return (action == "options" and args.get("intent") in TASKS and args.get("target") == "download"
            or action == "inspect" and args.get("view") in ("builds", "downloads")
            or action == "preview" and str(args.get("ref")).startswith("pkg-")
            or action == "apply" and str(args.get("plan_ref")).startswith("file-"))


def _audit(grant, scope):
    # Only the built-in console defaults to shared build visibility. Explicit
    # policies (including []) override this. Do not infer roles from actor IDs.
    broad = {"build_history": "others", "build_logs": "logs"}[scope]
    return (grant.has("audit", broad) or grant.has("audit", scope)
            or "audit" not in grant.data and grant.data.get("token_env") == "LOOM_DEVOPS_LOCAL_CONSOLE")


def _access(grant, row, *, history=False):
    return (grant.sees(row) and grant.has("sources", row["source"])
            and (not row.get("actor") or row["actor"] == grant.actor
                 or (_audit(grant, "build_history") if history else grant.has("audit", "others"))))


def targets(db, site, grant, nodes, app):
    for key, record in db.all("project").items():
        if (app and key != app or record.get("removed") or not record.get("build_targets")
                or not _access(grant, record)):
            continue
        src = site["sources"].get(record["source"], {})
        revision = src.get("current")
        ref = src.get("revisions", {}).get(revision)
        if not ref or revision in src.get("retired", []):
            continue
        origin = sources.origin(src, revision, ref["digest"]) or {}
        for target, definition in record["build_targets"].items():
            matches = build_oi.matches(nodes, definition)
            yield dict(application=key, target=target, revision=revision, commit=origin.get("commit"),
                       nodes=[n["id"] for n in matches], **definition)


def file_id(rid, name):
    return digest([rid, name])


def file_path(db, sha):
    require(re.fullmatch("[0-9a-f]{64}", sha), "invalid_digest")
    return db.path / "artifacts" / sha


def _base(site):
    base = site.get("download_base_url", "").rstrip("/")
    url = urlsplit(base)
    require(not base or (url.hostname and not url.username and not url.password and not url.query
                         and not url.fragment and (url.scheme == "https" or
                         url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))),
            "invalid_download_base")
    return base


def files(db, site, rid, release, shares=None):
    for item in release.get("files", []):
        key = file_id(rid, item["name"])
        share = (db.get("download_binding", key, False) if shares is None else shares.get(key)) or {}
        url = "/artifacts/" + rid + "/" + item["name"]
        info = dict(item, url=url, published=bool(share.get("published")),
                    withdrawn=bool(share and not share["published"]))
        if info["published"]:
            info["public_url"] = _base(site) + "/downloads/" + share["id"] + "/" + rid + "/" + item["name"]
        yield info


def download(db, parts, authenticate):
    require(len(parts) in (3, 4), "not_found")
    kind, rid, name = parts[0], label(parts[-2]), label(parts[-1])
    rel = db.get("release", rid)
    site = db.site()
    require(not rel.get("pruned") and rel.get("package"), "not_found")
    if kind == "downloads" and len(parts) == 4:
        share = db.get("download_binding", file_id(rid, name))
        require(share["published"] and share["id"] == parts[1], "not_found")
    else:
        require(kind == "artifacts" and len(parts) == 3, "not_found")
        grant = Grant(site, authenticate())
        grant.check("history", rel)
        require(_access(grant, rel, history=True), "denied")
    artifact = next((f for f in rel["files"] if f["name"] == name), None)
    require(artifact, "not_found")
    return artifact, file_path(db, artifact["sha256"])


def can_share(grant, rel):
    return (_access(grant, rel) and not rel.get("pruned") and bool(rel.get("package"))
            and all(grant.has("actions", a) for a in ("history", "share_artifact", "preflight", "get_operation")))


def _files(db, site, grant, app, release_id=None):
    grant.check("history", {})
    if release_id:
        releases = [(release_id, db.get("release", release_id, False))]
        shares = None
    else:
        releases = db.all("release").items()
        shares = db.all("download_binding")
    for rid, rel in releases:
        if (not rel or not rel.get("package") or rel.get("pruned") or not _access(grant, rel)
                or app and app != rel["project"]):
            continue
        for item in files(db, site, rid, rel, shares):
            yield dict(item, application=rel["project"], release_id=rid, created=rel["created"],
                       revision=rel["revision"], commit=rel["origin"]["commit"],
                       platform=rel["package"]["platform"])


def _history(db, grant, app):
    if not grant.has("actions", "history"):
        return
    for oid, op, candidate, package in db.build_index(app):
        if (not grant.sees(op) or not _access(grant, candidate, history=True)
                or op["actor"] != grant.actor and not _audit(grant, "build_history")):
            continue
        receipt = {k: op[k] for k in ("created", "finished", "status", "code", "release_id") if k in op}
        row = dict(receipt, operation_id=oid, actor=op["actor"], application=op["project"], revision=candidate["revision"],
                   commit=candidate["commit"], artifacts=[])
        if package:
            row.update(node=package["node"]["id"], host=package["node"]["host"], target=package["target"],
                       platform=package["definition"]["platform"])
        if _audit(grant, "build_logs"):
            row["logs"] = "\n".join(s["step"] for s in op.get("steps", []))
        yield row


def _log_tail(text):
    # Treat previously saved worker output the same as newly received logs.
    # Strip terminal controls before matching names split by colour escapes.
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text[-4096:])
    text = re.sub(r"(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
                  "[redacted]", text)
    text = re.sub(r"(?i)\b[\w+.-]+://[^\s/@]+@", "[redacted]@", text)
    text = re.sub(r"""(?i)(authorization|cookie|password|passwd|token|secret|api[_-]?key|private[_-]?key)"""
                  r"""["']?(?:[:=]|[ \t])[^\r\n]*""", r"\1 [redacted]", text)
    return re.sub(r"(?i)\b(?:bearer\s+|github_pat_|gh[pousr]_|sk-)[\w./+=-]+", "[redacted]", text)


def _details(db, site, grant, rows):
    for row in rows:
        if row.get("package_kind"):
            continue
        if _audit(grant, "build_logs"):
            log = db.get("build_log", row["operation_id"], False)
            if log and log.get("text"):
                row["logs"] = _log_tail(log["text"])
        if row.get("release_id"):
            rel = db.get("release", row["release_id"], False)
            if rel and not rel.get("pruned") and _access(grant, rel, history=True):
                row["artifacts"] = [dict(f, can_share=can_share(grant, rel))
                                    for f in files(db, site, rel["release_id"], rel)]
                if not rel.get("package"):
                    row["digests"] = rel.get("artifacts", {})


def _choices(db, site, grant, kind, app=None, nodes=(), release_id=None):
    if not grant.has("actions", "get_operation") or not grant.has("actions", "preflight"):
        return
    if kind == "build":
        if not grant.has("actions", "build"):
            return
        rows = targets(db, site, grant, nodes, app)
    else:
        if not grant.has("actions", "share_artifact"):
            return
        rows = (f for f in _files(db, site, grant, app, release_id)
                if f["published"] == (kind == "withdraw"))
    for row in rows:
        key = digest([grant.actor, kind, {k:v for k,v in row.items() if k != "nodes"}, digest(site)])
        item = dict(row, intent=kind, ref="pkg-" + kind + "-" + key)
        if kind == "build":
            item.update(parameter="changes", optional=["node"], hint="默认按空闲容量自动匹配，可传 changes.node。文件默认私有。")
        else:
            item["target"] = "download"
            item["hint"] = ("任何持有链接的人都能下载此文件。" if kind == "distribute"
                            else "立即停止此公开链接，不删除版本或文件。")
        yield item


def _preview(db, actor, args):
    from manager.plan import preview
    fields(args, "ref", "changes")
    ref = label(args["ref"])
    kind = ref.split("-")[1]
    require(kind in TASKS)
    before = db.site()
    grant = Grant(before, actor)
    grant.check("status", {})
    grant.check("preflight", {})
    nodes = build_oi.discover(before.get("build_oi")) if kind == "build" else []
    with db.atomic():
        site = db.site()
        require(site == before, "stale_option")
        item = next((i for i in _choices(db, site, grant, kind, nodes=nodes) if i["ref"] == ref), None)
        require(item, "stale_option")
        app = item["application"]
        changes = args.get("changes", {})
        if kind == "build":
            fields(changes, "", "node")
            matches = [n for n in build_oi.matches(nodes, item) if n["id"] == changes.get("node", n["id"])]
            require(matches, "no_build_node")
            node = matches[0]
            require(node["busy"] < node["capacity"], "build_node_busy")
            definition = db.get("project", app)["build_targets"][item["target"]]
            inputs = dict(project=app, revision=item["revision"], build_target=item["target"],
                          node={k: node[k] for k in ("id", "host", "revision")}, definition=definition)
            result = preview(db, site, grant, dict(action="build", input=inputs))
            if result["state"] == "ready":
                result.update(next="apply" if result["approval"] == "approved" else "await_approval",
                              node=node["id"], target=item["target"], application=app, intent=kind,
                              revision=item["revision"], commit=item["commit"],
                              platform=item["platform"], outputs=item["outputs"])
            return result
        fields(changes)
        grant.approved("share_artifact", dict(project=app))
        plan_ref = new("file")
        db.put("plan", plan_ref, dict(project=app, actor=actor, action="share_artifact",
               item=item, expires_at=now()+300000, plan_ref=plan_ref))
        return dict(item, plan_ref=plan_ref, approval="approved", state="ready", next="apply", expires_in_seconds=300)


def _share(db, actor, args):
    from manager.api import visible
    check("publish", args)
    with db.atomic():
        site = db.site()
        grant = Grant(site, actor)
        plan = db.get("plan", args["plan_ref"])
        require(plan["actor"] == actor and plan["action"] == "share_artifact", "denied")
        grant.check("get_operation", plan)
        grant.approved("share_artifact", plan)
        if plan.get("operation_id"):
            return visible(grant, db.get("operation", plan["operation_id"]))
        item = plan["item"]
        require(plan["expires_at"] >= now(), "plan_expired")
        rid = item["release_id"]
        require(item in _choices(db, site, grant, item["intent"], plan["project"], release_id=rid), "stale_plan")
        enabled = item["intent"] == "distribute"
        key = file_id(rid, item["name"])
        share = dict(id=new("link"), published=enabled, release_id=rid, name=item["name"], sha256=item["sha256"])
        db.put("download_binding", key, share)
        oid = new("op")
        op = dict(operation_id=oid, actor=actor, target="download", action=item["intent"], status="succeeded",
                  plan_ref=plan["plan_ref"], project=plan["project"], release_id=rid,
                  name=item["name"], sha256=item["sha256"], created=now(), finished=now(), steps=[])
        if enabled:
            op["public_url"] = _base(site) + "/downloads/" + share["id"] + "/" + rid + "/" + item["name"]
        db.put("plan", plan["plan_ref"], dict(plan, operation_id=oid))
        db.put("operation", oid, op)
        return op


def interact(db, actor, action, args):
    if action == "apply":
        return _share(db, actor, args)
    if action == "preview":
        try:
            return _preview(db, actor, args)
        except Refusal as exc:
            if exc.code == "denied":
                raise
            return dict(state="blocked", code=exc.code, hint=HINT.get(exc.code, "请重新核对构建目标、来源与节点。"))
    optional = "application cursor limit query area"
    if action == "options":
        optional += " target"
    if action == "options" and args.get("intent") in SHARE:
        optional += " release_id"
    fields(args, "intent" if action == "options" else "view", optional)
    app = label(args["application"]) if "application" in args else None
    require(type(args.get("limit", 10)) is int and 1 <= args.get("limit", 10) <= 50
            and isinstance(args.get("cursor", ""), str) and isinstance(args.get("query", ""), str))
    site = db.site()
    grant = Grant(site, actor)
    grant.check("status", dict(project=app))
    kind = args.get("intent", args.get("view"))
    extra = {}
    nodes = []
    if kind in ("builds", "build") and grant.has("actions", "build"):
        try:
            nodes = build_oi.discover(site.get("build_oi"))
        except Refusal as error:
            extra.update(code=error.code, hint=HINT.get(error.code, "请检查构建授权。"))
    if action == "options":
        rid = label(args["release_id"]) if "release_id" in args else None
        items = _choices(db, site, grant, kind, app, nodes, release_id=rid)
    elif kind == "downloads":
        items = (f for f in _files(db, site, grant, app) if f["published"])
    else:
        extra.update(nodes=nodes, targets=list(targets(db, site, grant, nodes, app)),
                     can_build=grant.has("actions", "build"), can_share=grant.has("actions", "share_artifact"))
        # Native deployment builds run in executor.jobs. Only OI nodes can be
        # selected for downloadable file recipes in the targets above.
        if local := machine.deployment_builder(db, site, grant):
            extra["nodes"] = [local, *nodes]
        from manager.lifecycle import package_builds
        from manager import distribution
        extra["can_build_registry"] = distribution.allowed(grant) and app in distribution.applications(site, grant)
        items = list(_history(db, grant, app)) + list(package_builds(db, site, grant, app))
        items.sort(key=lambda row: row.get("created") or 0, reverse=True)
    q = args.get("query", "").casefold()
    rows = [i for i in items if not q or q in str(i).casefold()]
    result = page(rows, actor, args)
    if kind == "builds":
        _details(db, site, grant, result["items"])
    if action == "inspect":
        result[kind] = result.pop("items")
    else:
        result["total"] = len(rows)
        if not rows:
            result.setdefault("hint", "没有匹配的构建或文件，请用 inspect(view=builds) 核对应用、授权与制品。")
    return dict(result, **extra)
