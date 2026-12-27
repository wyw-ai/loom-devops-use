"""Browser-only control of a site GitHub App and scoped repository selection."""

import re
from urllib.parse import urlsplit

from providers import github_access as access
from sdk.contract import fields, label, require


ACTIONS = {"github_app." + action for action in ("start", "finish", "status", "disconnect")}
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


def reader(actor, repository):
    """Only an explicit site ACL + broker approval can select an installation."""
    if not actor:
        return None
    cfg = access.configuration()
    web = _config(cfg, actor)
    if not web:
        return None
    bound = _reader(cfg, web)
    reply = access.metadata(bound, "app_access", {"repository": repository})
    require(isinstance(reply.get("allowed"), bool), INVALID)
    return bound if reply["allowed"] else None


def _request(action, args, session):
    if action == "start":
        fields(args, "", "existing organization")
        require(len(args) <= 1 and type(args.get("existing", False)) is bool)
        if "organization" in args:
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


def _status(reply):
    from providers.github import canonical
    active = reply.get("connected")
    require(isinstance(active, bool), INVALID)
    result = dict(configured=True, connected=active, repositories=[])
    if reply.get("registration_required") is True:
        require(not active, INVALID)
        return dict(result, registration_required=True)
    slug = reply.get("slug")
    require(isinstance(slug, str) and re.fullmatch("[A-Za-z0-9-]{1,100}", slug), INVALID)
    result["slug"] = slug
    if active:
        owner, iid = reply.get("owner"), reply.get("installation_id")
        require(type(iid) is int and iid > 0 and isinstance(owner, str) and re.fullmatch(LOGIN, owner), INVALID)
        result.update(installation_id=iid, owner=owner)
        rows = reply.get("repositories")
        require(isinstance(rows, list) and len(rows) <= 5000, INVALID)
        for row in rows:
            require(isinstance(row, dict), INVALID)
            name, branch = row.get("full_name"), row.get("default_branch")
            require(isinstance(name, str) and name.partition("/")[0].lower() == owner.lower()
                    and canonical("https://github.com/" + name) == "https://github.com/" + name
                    and isinstance(branch, str), INVALID)
            result["repositories"].append(dict(full_name=name, default_branch=branch))
    return result


def call(actor, origin, session, action, args):
    require(action in ACTIONS, "denied")
    cfg = access.configuration()
    if action == "github_app.status" and "web_app" not in cfg:
        fields(args)
        return dict(configured=False, connected=False, repositories=[])
    web = _config(cfg, actor, admin=action != "github_app.status")
    require(web and web.get("origin") == origin, "denied")
    control = access.endpoint(cfg, web.get("control_key_file"))
    require(control != _reader(cfg, web), INVALID)
    op = action.split(".")[1]
    payload = _request(op, args, session)
    reply = access.metadata(control, "app_" + op, payload, limit=2 << 20)
    if "url" in reply:
        require(op in ("start", "finish"), INVALID)
        return _redirect(reply, origin)
    return dict(_status(reply), can_manage=actor in web["admins"])
