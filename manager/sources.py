"""Describe publication origins separately from where future updates come from."""
import json
import re
import socket

from sdk.contract import Refusal, digest, label, require
from manager.state import Grant

PUBLIC = ("kind", "label", "location", "artifact", "ref", "repository", "mode", "hint",
          "build_provider", "workflow", "branch")
ORIGIN = ("kind", "label", "location", "artifact", "ref", "repository", "commit", "tree",
          "sha256", "verified", "run_id", "dependencies", "platform", "build_provider",
          "workflow", "branch", "private", "authorization")
MISSING = "请管理员登记仓库、工作区或制品源，再从应用详情更换来源。既有 Release 仍可按授权复用。"
MANUAL = "仅登记了本地快照。请由发布方导入新制品或绑定可检查的持续来源。"
SERVICE_ERRORS = {
    "github_build_pending": "github_build_pending",
    "github_configuration": "github_service_configuration",
    "github_service_authorization_required": "github_service_authorization_required",
    "github_login_required": "github_service_authorization_required",
    "github_login_expired": "github_service_authorization_required",
    "github_access_denied": "github_service_access_denied",
    "github_not_authorized": "github_service_access_denied",
    "github_not_found": "github_service_source_unavailable",
}


def select(row, fields):
    return {k:row[k] for k in fields if k in row}


def describe(source):
    """No host paths, transport settings or bearer credentials cross this boundary."""
    config = source.get("upstream")
    if not config:
        return dict(kind="unbound", label="尚未绑定更新来源", mode="unbound", hint=MISSING)
    view = select(config, PUBLIC)
    if view.get("repository") and not re.fullmatch(
            r"https://github.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", view["repository"]):
        return dict(kind="unbound", label="来源地址无效", mode="unbound",hint=MISSING)
    view.setdefault("label", view.get("repository") or view.get("location") or "已登记制品")
    view.setdefault("mode", "manual" if config["kind"]=="manual" else "auto")
    if config["kind"]=="github":
        current = source.get("revisions", {}).get(source.get("current"), {})
        private = (current.get("origin") or {}).get("private") is True
        if (current.get("origin") or {}).get("authorization") == "github_app":
            view["authorization"] = "github_app"
            view.setdefault("hint", "该版本通过 GitHub App 读取。后续取件按已登记的仓库地址自动匹配当前身份可用的个人或组织授权。")
        elif private or config.get("build_provider") == "github_actions":
            view["authorization"] = "personal"
            view.setdefault("hint", "后续取件按已登记的仓库地址优先匹配当前身份可用的 GitHub App 授权，无需指定账号。")
        else:
            view["authorization"] = "personal_or_public"
            view.setdefault("hint", "公开源码无需登录。站点按仓库地址自动匹配当前身份可用的 GitHub App 授权。")
    if config["kind"]=="github_release":
        if "github_service" in config:
            view["delivery"] = "github_use"
            view["authorization"] = "github_app"
            provider = view.setdefault("build_provider", "devops")
            view.setdefault("hint", "无人值守更新使用 GitHub App 安装授权，通过 github-use 检查 GitHub Actions 构建产物。"
                            if provider == "github_actions" else
                            "无人值守更新使用 GitHub App 安装授权，通过 github-use 读取源码，由 DevOps 构建。")
        else:
            inbox = config.get("inbox") and config.get("transport")!="github_release"
            view["delivery"]="ci_receipt" if inbox else "github_release"
            if inbox:
                view["authorization"] = "ci_receipt"
                view.setdefault("hint","只检查本站已签收的 CI 构建。未签收的提交不会进入候选。")
    if config["kind"]=="image":
        view.setdefault("hint","仅检查站点已核准的固定镜像。更新前请核准镜像摘要与候选版本。")
    if view["mode"]=="manual":
        view.setdefault("hint", MANUAL)
    if source.get("current"):
        view["revision"]=source["current"]
    return view


def origin(source, revision, fingerprint):
    record = source.get("revisions",{}).get(revision,{})
    if record.get("digest") != fingerprint:
        return None
    proof = record.get("origin")
    if proof:
        return select(proof, ORIGIN)
    if source.get("github") and source.get("upstream") and re.fullmatch("[0-9a-f]{40}", revision):
        return dict(kind="github", label=source["upstream"]["repository"],
                    repository=source["upstream"]["repository"],commit=revision,verified=True)
    return None


def actual(site, grant, release):
    if not release or not grant.has("sources",release.get("source")):
        return None
    if release.get("origin"):
        return select(release["origin"], ORIGIN)
    record = origin(site["sources"].get(release["source"],{}),
                    release.get("revision"), release.get("digest"))
    if record:
        return record
    return dict(kind="manual",label="历史快照，未记录构建出处",verified=False)


def decorate(db, site, grant, kind, record, result):
    if kind == "project":
        key=record.get("source")
        if key and grant.has("sources",key) and key in site["sources"]:
            result["update_source"]=describe(site["sources"][key])
    elif kind in ("deployment", "release") and record.get("release_id"):
        release=record if kind=="release" else db.get("release",record["release_id"],False)
        if release and release.get("project")==record.get("project"):
            value=actual(site,grant,release)
            if value:
                result["origin"]=value
    return result


def comparison(site, grant, running, candidate):
    source=site["sources"][candidate["source"]]
    view=describe(source)
    current=actual(site,grant,running)
    upstream=origin(source,candidate["revision"],candidate["digest"])
    changed=any(running[k]!=v for k,v in candidate.items())
    state="available" if changed else "current"
    hint="可用 options(intent=update, deployment=部署标识) 取得候选并预览 candidate 版本。" if changed else "当前运行版本与来源一致。"
    if view["mode"] in ("unbound","manual"):
        state=view["mode"]
        hint=view.get("hint", MANUAL)
        if changed:
            hint+=" 另有已登记的版本可预览，无法证明它是上游最新版。"
    elif changed and current and upstream and current.get("repository") and (
            current.get("repository")!=upstream.get("repository") or
            (current.get("ref") and upstream.get("ref") and current["ref"]!=upstream["ref"])):
        state="diverged"
        hint="当前制品和候选的仓库或分支不同，请核对来源后手动选择版本。"
    return dict(update_source=view,origin=current,candidate_origin=upstream,
                update_state=state,hint=hint)


def request_sync(path, source, expected):
    """Only a registered source key can be sent. No model-supplied path or URL."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(16)
        conn.connect(path)
        conn.sendall(json.dumps(dict(source=label(source),expected=expected)).encode()+b"\n")
        with conn.makefile("rb") as f:
            response=json.loads(f.readline(1024))
    require(isinstance(response, dict), "source_unavailable")
    code = response.get("code")
    require(response.get("ok") is True, code if isinstance(code, str) and code in SERVICE_ERRORS
            else "source_unavailable")
    return response["revision"]


def github_refresh(db, actor, key, model, policy):
    from manager import intake
    from manager.builds import describe
    from sdk.manifest import snapshot
    with db.atomic():
        site=db.before_intake()
        entry=intake._catalog(db)["projects"][model["project"]]
        pool=site["github"][entry["host"]]
        require(intake._enabled(Grant(site,actor),entry["host"]), "denied")
        require(db.site()["sources"][key] == policy and db.get("project", model["project"]) == model,
                "stale_plan")
    target=dict(repository=entry["repository"],project=model["project"],**intake.settings(entry))
    with intake._snapshot(db,actor,target,entry["port"],pool,digest(site)) as (latest,data,version):
        require(not db.pending() and data["projects"][model["project"]]==entry
                and db.get("project",model["project"])==model, "stale_plan")
        grant=Grant(latest,actor)
        require(intake._enabled(grant,entry["host"]),"denied")
        require(version["kind"]==entry["kind"] and version["port"]==entry["port"]
                and model["manifest"]==version["manifest"], "source_changed")
        info=data["projects"][model["project"]]
        require(key==info["source"],"stale_plan")
        # A cache hit must still match the newly fetched tree before this check
        # can advertise a verified candidate or call a running version current.
        require(snapshot(db.path / "github" / version["digest"]) == version["digest"], "source_changed")
        intake._pin(db, info, version)
        refreshed = describe(model, version.get("discovery"))
        if refreshed != model:
            db.put("project", model["project"], dict(refreshed, revision=model["revision"] + 1))
        db.put("catalog","github",data)
        return version["revision"]


def _repository_check(actor, scope, repository, commit):
    """Check an operator-recorded source. No archive, build, or candidate is created."""
    from providers import github, github_app, github_access
    try:
        slug = github.canonical(repository).removeprefix("https://github.com/")
        require(re.fullmatch(r"[0-9a-f]{40}", commit), "invalid_github_revision")
        reader = github_app.reader(actor, slug, scope=scope)
        if not reader:
            return dict(state="unmatched")
        result = {}
        for key, ref in (("head", "HEAD"), ("recorded_commit", commit)):
            info = github_access.metadata(reader, "resolve", dict(repository=slug, ref=ref))
            sha = info["commit"]
            require(info["repository"].lower() == slug.lower() and re.fullmatch("[0-9a-f]{40}", sha)
                    and (ref == "HEAD" or sha == commit), "invalid_github_revision")
            result[key] = sha
        return dict(result, state="readable", different=commit != result["head"],
                    artifact_verified=False, hint="已核实历史提交和默认分支。源码变化不代表已有可发布的制品。")
    except (Refusal, OSError, ValueError, TypeError, KeyError, AttributeError):
        return dict(state="unavailable")


def refresh(db,actor,args):
    """Authorize before touching the origin. Never do remote I/O under the PG lock."""
    with db.atomic():
        site=db.site()
        dep=db.get("deployment",args["deployment"])
        grant=Grant(site,actor)
        grant.check("check_updates",dep)
        model=db.get("project",dep["project"])
        key=model["source"]
        require(grant.has("sources",key) and grant.has("sources",db.get("release",dep["release_id"])["source"]),
                "source_denied")
        require(args.get("component","project")=="project","unknown_component")
        src=site["sources"].get(key,{})
        check = None
        if not src.get("upstream") or describe(src)["mode"]!="auto":
            from providers import github_managed
            # Only a recorded, currently running local snapshot may supply the
            # repository. Never accept an arbitrary URL in an update check.
            source = describe(src)
            if source["kind"] != "manual" or not db.get("adoption", dep["deployment"], False):
                return None
            running = db.get("release", dep["release_id"])
            proof = actual(site, grant, running) or {}
            repo, commit = proof.get("repository"), proof.get("commit")
            if not (repo and commit and repo == source.get("repository") and commit == source.get("ref")
                    and running["source"] == key and running["revision"] == src.get("current")):
                return None
            scope = github_managed.read_scope(db, site, actor)
            if scope is None:
                return None
            check = dict(source=key, release_id=dep["release_id"], repository=repo, commit=commit)
        if db.pending():
            return None if check else False
    if check:
        check["repository_check"] = _repository_check(actor, scope, repo, commit)
        return check
    try:
        if src.get("github"):
            rev=github_refresh(db,actor,key,model,src)
        else:
            path=site.get("source_socket")
            require(path, "source_unavailable")
            rev=request_sync(path,key,digest(src))
        return (key,rev)
    except Refusal as e:
        if src.get("github") and e.code.startswith(("github_", "invalid_github_")):
            return e.code
        if src["upstream"]["kind"] == "github_release" and "github_service" in src["upstream"]:
            return SERVICE_ERRORS.get(e.code, False)
        return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def checked(result, observed):
    if isinstance(observed, dict):
        proof = result.get("origin") or {}
        source = result.get("update_source") or {}
        if (source.get("kind") == "manual" and observed["source"] == result["source"]
                and observed["release_id"] == result["current_release_id"]
                and observed["repository"] == proof.get("repository") == source.get("repository")
                and observed["commit"] == proof.get("commit") == source.get("ref")):
            result["repository_check"] = observed["repository_check"]
        return result
    if observed is not None and observed != (result["source"],result["candidate"]):
        result.update(update_state="unavailable",change=False,
                      hint="未能核实最新版本。候选仅为已登记的快照，请检查上游交付、在途操作和来源授权后重试。")
        if isinstance(observed, str):
            from manager.interaction import HINT
            result["code"] = observed
            if observed in HINT:
                result["hint"] = HINT[observed] + "候选仅为已登记的快照。"
    return result


def restrict(grant, action, args, site, db):
    """Optional one-deployment, one-upstream build delegation, including on replay."""
    if grant.local or "updates_only" not in grant.data:
        return
    require(action=="publish" and set(args)=={"deployment","revision"}, "denied")
    dep=db.get("deployment",args["deployment"])
    row=grant.data["updates_only"].get(dep["deployment"])
    require(row and dep["state"]=="running", "denied")
    app=db.get("project",dep["project"])
    src=site["sources"][app["source"]]
    candidate=src.get("revisions",{}).get(args["revision"],{}).get("origin",{})
    require(src.get("current")==args["revision"] and candidate.get("verified") is True
            and candidate.get("repository")==row["repository"] and candidate.get("commit")==row["commit"]
            and candidate.get("sha256")==row["sha256"] and args["revision"]!=dep.get("version"),"denied")
