"""Subscribed, immutable catalogs. Repository files describe choices, never commands."""
from pathlib import Path
import re
import tempfile

from providers import github, github_managed
from sdk.contract import digest, fields, label, loads, require
from manager.state import now

OFFICIAL = "https://github.com/wyw-ai/loom-app-center"
BUNDLED = Path(__file__).resolve().parents[1] / "catalog/official.json"
MAX_BYTES = 1024 * 1024
SOURCE_ACTIONS = ("store_add", "store_sync", "store_disable", "store_enable", "store_remove")


def _text(value, limit=256):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()
            and value.strip() == value, "invalid_catalog")


def _list(values):
    require(isinstance(values, list) and 0 < len(values) <= 128, "invalid_catalog")
    for value in values:
        label(value)
    require(len(values) == len(set(values)), "duplicate_catalog_member")


def validate(data, url):
    fields(data, "version id name items", "recipes")
    require("recipes" not in data or data["recipes"] == "recipes.json", "invalid_recipe")
    require(type(data["version"]) is int and data["version"] == 1, "invalid_catalog_version")
    official = url.lower() == OFFICIAL.lower()
    require((label(data["id"]).lower() == "loom") == official and
            data["id"] == data["id"].lower(), "catalog_identity_conflict")
    _text(data["name"], 100)
    require(isinstance(data["items"], list) and 0 < len(data["items"]) <= 500, "invalid_catalog")
    by_id = {}
    for item in data["items"]:
        common = "id kind name version description category platforms"
        fields(item, common, "icon requirements group source launch members requires inputs bindings")
        key = label(item["id"])
        require(key not in by_id and key == key.lower(), "duplicate_catalog_item")
        by_id[key] = item
        for k in ("name", "description", "category", "version", "requirements", "launch"):
            if k in item:
                _text(item[k], 500)
        label(item.get("icon", "box"))
        _list(item["platforms"])
        if item["kind"] == "app":
            fields(item, common + " source", "icon requirements group launch requires inputs bindings")
            require(item.get("group", "infra") in ("loom", "infra"), "invalid_catalog")
            source = item["source"]
            fields(source, "", "official repository manifest image port package_kind application registry")
            if {"package_kind", "application", "registry"} & source.keys() or {"inputs", "bindings", "requires"} & item.keys():
                require(source.get("package_kind") == "app" and "repository" in source
                        and "image" not in source, "invalid_catalog")
                for field in ("application", "registry"):
                    if field in source:
                        label(source[field])
                if "requires" in item:
                    _list(item["requires"])
                for k in ("inputs", "bindings"):
                    if k in item:
                        require(isinstance(item[k], dict) and 0 < len(item[k]) <= 32, "invalid_catalog")
                        for name, value in item[k].items():
                            label(name)
                            _text(value, 80)
                require(not (item.get("bindings", {}).keys() & item.get("inputs", {}).keys())
                        and set(item.get("bindings", {}).values()) <= set(item.get("requires", [])), "invalid_catalog")
            if "port" in source:
                require("image" in source and type(source["port"]) is int and
                        0 < source["port"] <= 65535, "invalid_catalog")
            if "official" in source:
                require(official and source["official"] == key, "catalog_identity_conflict")
            require(("repository" in source) != ("image" in source), "invalid_catalog")
            if "repository" in source:
                github.canonical(source["repository"])
            if "image" in source:
                require(isinstance(source["image"], str) and
                        re.fullmatch(r"[\w./:@-]{1,256}", source["image"], re.ASCII), "invalid_catalog")
            if "manifest" in source:
                path = source["manifest"]
                _text(path)
                require("repository" in source and "\\" not in path and ":" not in path
                        and not set(path.split("/")).intersection(("", ".", "..")), "invalid_catalog")
        else:
            require(item["kind"] in ("toolkit", "suite"), "invalid_catalog_kind")
            key_field = "requires" if item["kind"] == "toolkit" else "members"
            fields(item, common + " " + key_field, "icon requirements")
            _list(item[key_field])

    # Local references only. A second source cannot shadow a dependency.
    visited = {}
    def depth(key, path):
        require(key in by_id, "unknown_catalog_member")
        require(key not in path and len(path) < 12, "catalog_cycle")
        if key not in visited:
            row = by_id[key]
            edges = row.get("members", [])
            if row["kind"] == "app":
                edges = row.get("requires", [])
                require(all(by_id.get(k, {}).get("kind") == "app" for k in edges), "unknown_catalog_member")
                require(all(by_id[k]["source"].get("package_kind") == "app"
                            for k in row.get("bindings", {}).values()), "invalid_catalog")
            visited[key] = 1 + max((depth(k, path | {key}) for k in edges), default=0)
        require(visited[key] + len(path) <= 12, "catalog_cycle")
        return visited[key]
    for key in by_id:
        depth(key, set())
    return data


def read(path, url):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES, "catalog_file_required")
    try:
        data = loads(path.read_bytes().decode("utf-8-sig"))
    except (ValueError, RecursionError, OSError):
        require(False, "invalid_catalog")
    return validate(data, url)


def snapshot(data, url, commit, revision="", private=False):
    return dict(id=data["id"], name=data["name"], url=url, enabled=True, official=url.lower()==OFFICIAL.lower(),
                commit=commit, revision=revision, count=len(data["items"]), private=private,
                fingerprint=digest(data), synced_at=now(), items=data["items"])


def default():
    data = read(BUNDLED, OFFICIAL)
    return dict(snapshot(data, OFFICIAL, ""), synced_at=0, bundled=True)


def administrative(grant):
    return (grant.local or
            (grant.has("actions", "manage_store") and grant.has("approvals", "manage_store")) or
            grant.data.get("token_env") == "LOOM_DEVOPS_LOCAL_CONSOLE"
            and grant.has("actions", "save_project") and grant.has("approvals", "save_project"))


def visible(source, grant):
    return (not source.get("removed") and
            (not source.get("private") or administrative(grant) or grant.has("store_sources", source["id"])))


def headers(source):
    return {k: v for k, v in source.items() if k != "items" and not k.startswith("_")}


def sources(db, site):
    result = db.all("store_source")
    if "loom" not in result:
        result["loom"] = default()
    local = (site.get("standard_oi") or {}).get("delivery")
    if local:
        require("delivery" not in result, "catalog_identity_conflict")
        data = dict(id="delivery", name="本机交付包", items=local)
        result["delivery"] = dict(snapshot(data, "", "", private=True), synced_at=0, local_delivery=True)
    return result


def fetch(db, actor, url, revision):
    url = github.canonical(url)
    require(isinstance(revision, str), "invalid_github_branch")
    pinned = bool(re.fullmatch("[0-9a-f]{40}", revision))
    proof = {}
    with tempfile.TemporaryDirectory(dir=db.path) as tmp:
        root = Path(tmp) / "repository"
        commit = github.fetch(url, root, actor=actor, scope=github_managed.read_scope(db, db.base_site(), actor),
                              revision=revision if pinned else None, branch="HEAD" if pinned else revision or "HEAD",
                              provenance=proof)
        data = read(root / "catalog.json", url)
        source = snapshot(data, url, commit, revision, private=proof.get("private", True))
        if data.get("recipes"):
            from manager import store_native
            store_native.subscribe(source, data, root, db.base_site(), actor)
        from manager import registry_recipes
        registry_recipes.subscribe(source, root)
        for item in data["items"]:
            descriptor = item.get("source", {})
            if descriptor.get("package_kind"):
                name = descriptor.get("application", item["id"])
                packages = source.get("_registry", {}).get(github.canonical(descriptor["repository"]), ())
                require("app/" + name in packages, "invalid_registry_recipes")
        return source


def modify(db, actor, intent, current, changes, rows):
    if intent == "store_add":
        fields(changes, "url", "revision")
        url = github.canonical(changes["url"])
        require(not any(not r.get("removed") and r["url"].lower() == url.lower() for r in rows.values()),
                "catalog_already_subscribed")
        updated = fetch(db, actor, url, changes.get("revision", ""))
        previous = rows.get(updated["id"])
        if previous:
            require(previous.get("removed") and previous["url"].lower() == url.lower(), "catalog_identity_conflict")
        return updated
    require(current and not current.get("removed"), "unknown_catalog")
    require(not current.get("local_delivery"), "catalog_identity_conflict")
    if intent == "store_sync":
        fields(changes, "", "revision")
        updated = fetch(db, actor, current["url"], changes.get("revision", current["revision"]))
        require(updated["id"] == current["id"], "catalog_identity_conflict")
        return dict(updated, enabled=current["enabled"])
    fields(changes, "")
    if intent == "store_remove":
        return dict(current, items=[], count=0, enabled=False, removed=True)
    return dict(current, enabled=intent == "store_enable")
