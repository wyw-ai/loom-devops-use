"""Browser-only control of a site GitHub App and scoped repository selection."""

import re
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlsplit

from providers import github_access as access
from providers import github_managed
from sdk.contract import Refusal, fields, label, loads, require


ACTIONS = {"github_app." + action for action in ("start", "finish", "status", "disconnect", "check")}
LOGIN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
INVALID = "github_configuration"


def _config(cfg, actor, *, admin=False):
    web = cfg.get("web_app")
    if web is None:
        return None
    require(isinstance(web, dict), INVALID)
    admins, readers = web.get("admins"), web.get("readers", [])
    require(isinstance(admins, list) and admins and isinstance(readers, list)
            and all(isinstance(a, str) and a and a != "*" for a in admins + readers), INVALID)
    if actor in admins or (not admin and actor in readers):
        return web
    return None


def _reader(cfg, web):
    services = cfg.get("services")
    require(isinstance(services, dict), INVALID)
    entry = services.get(label(web.get("service")))
    require(isinstance(entry, dict), INVALID)
    return access.endpoint(cfg, entry.get("key_file"))


def _configuration(actor, scope, origin=None):
    # A pre-existing external broker keeps its ACL, identity and current installation.
    cfg = access.configuration()
    if "web_app" in cfg:
        return cfg
    return github_managed.configuration(scope, actor, origin)


def _match(cfg, web, repository):
    if not web:
        return None, {"reason": "unmatched"}
    bound = _reader(cfg, web)
    reply = access.metadata(bound, "app_access", {"repository": repository})
    require(type(reply.get("allowed")) is bool and
            reply.get("reason", "unmatched") in ("scope", "disconnected", "unmatched"), INVALID)
    if "owner" in reply:
        require(isinstance(reply["owner"], str) and
                reply["owner"].lower() == repository.partition("/")[0].lower(), INVALID)
    return (bound if reply["allowed"] else None), reply


def match(actor, repository, *, scope=None):
    """Select only a site-authorized installation for this exact owner/repo."""
    cfg = _configuration(actor, scope) if actor else {}
    return _match(cfg, _config(cfg, actor), repository)


def reader(actor, repository, *, scope=None):
    return match(actor, repository, scope=scope)[0]


def public(repository):
    """Check the exact repository without credentials or redirects."""
    try:
        with closing(HTTPSConnection("api.github.com", timeout=12)) as conn:
            conn.request("GET", "/repos/" + repository, headers={"User-Agent": "Loom-DevOps"})
            with conn.getresponse() as response:
                if response.status == 404:
                    return False
                require(response.status == 200, "github_unavailable")
                info = loads(response.read(1 << 20))
                require(isinstance(info, dict) and info.get("private") is False and
                        isinstance(info.get("full_name"), str) and
                        info["full_name"].lower() == repository.lower(), "github_unavailable")
                return True
    except (HTTPException, OSError, ValueError):
        raise Refusal("github_unavailable") from None


def _identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value))
    return value


def _request(action, args, session):
    if action == "start":
        fields(args, "", "id existing organization")
        require(type(args.get("existing", False)) is bool)
        if "id" in args:
            _identifier(args["id"])
        if "organization" in args:
            require(len(args) == 1)
            org = args["organization"]
            require(isinstance(org, str) and re.fullmatch(LOGIN, org) and "--" not in org)
        return dict(args, session=session)
    if action == "finish":
        fields(args, "state", "installation_id code setup_action")
        require(isinstance(args["state"], str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", args["state"]))
        if "code" in args:
            require(isinstance(args["code"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", args["code"]))
        if "installation_id" in args:
            require(type(args["installation_id"]) is int and 0 < args["installation_id"] < 2**53)
        require(args.get("setup_action", "install") in ("install", "update", "request"))
        return dict(args, session=session)
    if action == "disconnect":
        fields(args, "id")
        return dict(id=_identifier(args["id"]))
    fields(args)
    return {}


def _redirect(reply, origin):
    link = reply["url"]
    require(isinstance(link, str) and link.isascii() and link.isprintable()
            and link.startswith("https://github.com/") and len(link) <= 4096, INVALID)
    url = urlsplit(link)
    require(url.netloc == "github.com" and not url.fragment, INVALID)
    if "manifest" in reply:
        require(re.fullmatch(r"/(?:settings|organizations/" + LOGIN + r"/settings)/apps/new", url.path), INVALID)
        manifest = reply["manifest"]
        callback = origin + "/github/callback"
        require(isinstance(manifest, dict) and manifest.get("public") is False
                and manifest.get("redirect_url") == manifest.get("setup_url") == callback
                and manifest.get("callback_urls") == [callback]
                and manifest.get("request_oauth_on_install", False) is False, INVALID)
        permissions = manifest.get("default_permissions", {})
        require(isinstance(permissions, dict) and permissions.get("contents") == "read"
                and set(permissions) <= {"contents", "metadata", "actions"}
                and set(permissions.values()) == {"read"}, INVALID)
        return {"url": link, "manifest": manifest}
    require(url.path == "/login/oauth/authorize" or
            re.fullmatch(r"/apps/[a-zA-Z0-9-]+/installations/new", url.path), INVALID)
    return {"url": link}


def _summary(row, admin):
    # Explicit allowlist. Never forward broker responses, credentials or inventory.
    require(isinstance(row, dict), INVALID)
    result = dict(id=_identifier(row.get("id")), kind=row.get("kind", "unknown"))
    require(result["kind"] in ("personal", "organization", "unknown"), INVALID)
    if "owner" in row:
        owner = row["owner"]
        require(isinstance(owner, str) and re.fullmatch(LOGIN, owner) and "--" not in owner, INVALID)
        result["owner"] = owner
    if "scope" in row:
        require(row["scope"] in ("legacy", "installation"), INVALID)
        result["scope"] = row["scope"]
    if "installation_id" in row:
        iid = row["installation_id"]
        require(type(iid) is int and 0 < iid < 2**53 and "owner" in row, INVALID)
        if admin and result["kind"] != "unknown":
            prefix = "/organizations/" + row["owner"] if result["kind"] == "organization" else ""
            result["settings_url"] = f"https://github.com{prefix}/settings/installations/{iid}"
    return result


def _status(reply, admin, external):
    rows = [dict(reply, id="external")] if external else reply.get("authorizations")
    require(isinstance(rows, list), INVALID)
    result = []
    for row in rows:
        item = _summary(row, admin)
        require(type(row.get("connected")) is bool, INVALID)
        item["connected"] = row["connected"]
        if row.get("registration_required") is True:
            require(not item["connected"], INVALID)
            item["registration_required"] = True
        else:
            slug = row.get("slug")
            require(isinstance(slug, str) and re.fullmatch("[A-Za-z0-9-]{1,100}", slug), INVALID)
            item["slug"] = slug
        if item["connected"]:
            require("installation_id" in row and "owner" in item, INVALID)
        result.append(item)
    return dict(configured=True, can_manage=admin, external=external, authorizations=result)


def _check(cfg, web, admin, args):
    from providers.github import canonical
    fields(args, "repository")
    name = canonical(args["repository"]).removeprefix("https://github.com/")
    bound, detail = _match(cfg, web, name)
    result = dict(repository=name, owner=name.partition("/")[0], can_manage=admin)
    if bound:
        info = access.metadata(bound, "resolve", dict(repository=name, ref="HEAD"))
        require(isinstance(info.get("repository"), str) and info["repository"].lower() == name.lower()
                and type(info.get("private")) is bool and isinstance(info.get("commit"), str)
                and re.fullmatch("[0-9a-f]{40}", info["commit"]), INVALID)
        result.update(state="authorized", private=info["private"], commit=info["commit"])
    elif public(name):
        return dict(result, state="public", private=False)
    else:
        result["state"] = detail.get("reason", "unmatched")
    if "id" in detail:
        result.update(_summary(detail, admin))
    return result


def call(actor, origin, session, action, args, *, scope=None, read_only=False):
    require(action in ACTIONS, "denied")
    cfg = _configuration(actor, scope, origin)
    external = not cfg.get("_managed")
    if action == "github_app.status" and "web_app" not in cfg:
        fields(args)
        return dict(configured=False, can_manage=False, authorizations=[])
    if action == "github_app.check" and "web_app" not in cfg:
        # A signed-in console user without a site grant still gets the public URL check.
        return _check(cfg, None, False, args)
    web = _config(cfg, actor)
    require(web and web.get("origin") == origin, "denied")
    admin = actor in web["admins"] and (external or not read_only)
    if action == "github_app.check":
        return _check(cfg, web, admin, args)
    require(admin or action == "github_app.status", "denied")
    control = access.endpoint(cfg, web.get("control_key_file"))
    require(control != _reader(cfg, web), INVALID)
    op = action.split(".")[1]
    payload = _request(op, args, session)
    if external and "id" in payload:
        require(payload.pop("id") == "external")
    if not external and op == "start" and "existing" in args:
        require("id" in args)
    reply = access.metadata(control, "app_" + op, payload, limit=2 << 20)
    if "url" in reply:
        require(op in ("start", "finish"), INVALID)
        return _redirect(reply, origin)
    return _status(reply, admin, external)
