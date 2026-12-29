"""Local Executor bindings for administrator-confirmed, revision-pinned source profiles.

Only the subscription provides metadata. Install preview may populate a verified cache;
the application/slot becomes durable only in the transaction accepting the installation.
"""
import re
from types import SimpleNamespace

from manager.plan import deployment_ref
from providers.github import canonical
from sdk.contract import Refusal, digest, fields, label, loads, require

KIND = "store_native"


def profiles(path, catalog):
    from host import seed_apps, seed_stack, seed_tools, standard
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024**2, "invalid_recipe")
    try:
        rows = loads(path.read_bytes())
    except (ValueError, OSError, RecursionError):
        raise Refusal("invalid_recipe") from None
    require(isinstance(rows, list) and 0 < len(rows) <= 128, "invalid_recipe")
    apps = {i["id"]: i for i in catalog["items"] if i["kind"] == "app"}
    found = {}
    for row in rows:
        fields(row, "id repository commit tree manifest driver", "inputs sources requires_login process runtime")
        app = label(row["id"])
        desc = apps.get(app, {}).get("source", {})
        require(app not in found and app not in standard.UNITS and not desc.get("official")
                and canonical(row["repository"]) == desc.get("repository")
                and row["manifest"] == desc.get("manifest") and bool(row["manifest"]), "recipe_source_mismatch")
        for key in ("tree", "commit"):
            require(isinstance(row[key], str) and re.fullmatch("[a-f0-9]{40}", row[key]), "invalid_recipe")
        for key in ("sources", "inputs"):
            values = row.get(key, [])
            require(isinstance(values, list) and len(values) <= 128
                    and len({label(v) for v in values}) == len(values), "invalid_recipe")
        require(isinstance(row.get("requires_login", False), bool), "invalid_recipe")
        driver = row["driver"]
        require(driver == "process" or driver == "apps" and app in seed_apps.UNITS
                or driver == "stack" and app in seed_stack.UNITS, "recipe_driver_unavailable")
        require(("process" in row) == (driver == "process"), "invalid_recipe")
        if "runtime" in row:
            require(driver == "stack", "invalid_runtime")
            seed_tools.validate(row["runtime"])
        found[app] = row
    return found


def subscribe(source, catalog, repo, site, actor):
    if not catalog.get("recipes") or not site.get("standard_oi"):
        return
    # Never use a subscriber's personal token on behalf of another actor.
    require(site["grants"].get(actor, {}).get("token_env") == "LOOM_DEVOPS_LOCAL_CONSOLE",
            "native_operator_required")
    rows = profiles(repo / "recipes.json", catalog)
    source.update(_profiles=rows, _operator=actor, fingerprint=digest([catalog, rows]),
                  local_recipes=[dict(id=app, repository=r["repository"], commit=r["commit"],
                                      driver=r["driver"], runtime=r.get("runtime", {}).get("repository"))
                                 for app, r in rows.items()])


def materialize(site, records):
    """Project accepted local sources separately from the immutable bootstrap profile."""
    if not records:
        return
    from manager.state import Grant
    zone = site["standard_oi"]["environment"]
    env = site["environments"][zone]
    for app, record in records.items():
        key, source = record["key"], record["source"]
        alias = "standard-" + app
        require(app not in env["slots"] and alias not in site["sources"]
                and key not in env["store_bindings"] and source["project"] == app, "store_binding_conflict")
        site["sources"][alias] = source
        env["slots"][app] = record["slot"]
        env["store_bindings"][key] = alias
        for actor, data in site["grants"].items():
            grant = Grant(site, actor)
            role = data.get("token_env")
            if not (role == "LOOM_DEVOPS_LOCAL_CONSOLE" or role == "LOOM_DEVOPS_LOCAL_AGENT"
                    and grant.has("store_sources", key.split("/")[0])):
                continue
            if grant.has("environments", zone):
                for category, value in (("sources", alias), ("projects", app),
                                        ("deployments", deployment_ref(zone, app))):
                    if not grant.has(category, value):
                        data.setdefault(category, []).append(value)
    # Grants are sets. Catalog choices include the site digest, so a JSON
    # round trip and the DB's newest-first scan must not reorder that digest.
    for data in site["grants"].values():
        for category in ("sources", "projects", "deployments"):
            if category in data:
                data[category].sort()


def prepare(db, site, source, entries, environment, actor):
    """Resolve only requested profiles and their declared source inputs. No builds here."""
    rows = source.get("_profiles", {})
    if not rows or site.get("standard_oi", {}).get("environment") != environment:
        return {}, {}
    from host import standard, seed_sources, seed_tools
    from manager.state import Grant
    from providers.github_managed import read_scope
    from pathlib import Path
    from start import lock

    scope = read_scope(db, site, source["_operator"])
    grant = Grant(site, actor)
    require(scope and (grant.data or {}).get("token_env") in
            ("LOOM_DEVOPS_LOCAL_CONSOLE", "LOOM_DEVOPS_LOCAL_AGENT"), "native_operator_required")
    granted = grant.data["token_env"] == "LOOM_DEVOPS_LOCAL_CONSOLE" or grant.has("store_sources", source["id"])
    require(granted and grant.has("actions", "publish") and grant.has("approvals", "publish"), "denied")
    env = site["environments"][environment]
    selected = {e["id"]: e for e in entries if e["id"] in rows}
    pending, errors = {}, {}
    for app, entry in selected.items():
        if entry["key"] in env["store_bindings"]:
            continue
        if app in env["slots"] or "standard-" + app in site["sources"]:
            errors[app] = "store_binding_conflict"
        else:
            pending[app] = rows[app]
    if not pending:
        return {}, errors
    # Cache by complete approved profile, including the pinned build inputs. Only siblings
    # in this source or bootstrap inputs may participate. Never import a second catalog.
    seed = loads((standard.DEV / "catalog/seed.json").read_bytes())
    available = {r["id"]: r for r in seed}
    require(not available.keys() & rows.keys(), "store_binding_conflict")
    available.update(rows)
    wanted = set(pending)
    for row in pending.values():
        wanted.update(row.get("sources", []))
    root = db.path / ("src-" + digest([source["url"], rows, seed]))
    realm = env["resources"]["bus"]["outputs"]["service_id"].removesuffix("-redis")
    recipes = seed_sources.Recipes(db.path, {}, realm)
    with lock(db.path / ("." + root.name + ".lock")):
        root.mkdir(mode=0o700, exist_ok=True)
        require(root.resolve() == root, "invalid_path")
        # Reuse only verified bootstrap inputs. Some are public and the reader for
        # the new subscription may intentionally be scoped to private repositories.
        for part in seed:
            if part["id"] in wanted:
                seed_sources.copy_input(db.path.parent / "sources", root, part)
        paths, missing = seed_sources.load_sources(root, [available[a] for a in sorted(wanted) if a in available],
                                                  scope, Path("/opt/seed"), actor=source["_operator"])
        recipes.register(list(pending.values()), paths, missing, standard.HERE, standard.UNITS)
    errors.update(recipes.missing)
    records = {}
    for app, package in recipes.packages.items():
        row = pending[app]
        try:
            if "runtime" in row:
                seed_tools.asset(row["runtime"])
            config = standard.configure(db.path, {}, realm, {}, SimpleNamespace(packages={app: package}, missing={}))
            raw = config["sources"]["standard-" + app]
            key = selected[app]["key"]
            raw["store_key"] = key
            raw.pop("official", None)
            records[app] = dict(key=key, source=raw, slot=config["environments"][environment]["slots"][app],
                                profile=row, package=package, origin=source["commit"],
                                inputs={name: dict(path=str(paths[name]), digest=standard.snapshot(paths[name]))
                                        for name in row.get("sources", [])})
        except Refusal as exc:
            errors[app] = exc.code
    return records, errors


def accept(db, plan):
    pending = plan.get("_native", {})
    if not pending:
        return
    selected = {s.get("application") for s in plan["steps"] if s["state"] in ("install", "waiting")}
    records = {app: rec for app, rec in pending.items() if app in selected}
    site = db.site()
    materialize(site, records)
    for app, record in records.items():
        db.put(KIND, app, record)


def attach(runtime, app, record):
    """The standard worker only dispatches a recipe persisted at approved install."""
    source = record["source"]
    expected = source["revisions"][source["current"]]["digest"]
    require(app == record["profile"]["id"] == source["project"]
            and record["package"]["origin"]["commit"] == record["profile"]["commit"]
            and record["key"] == source.get("store_key"), "source_binding_conflict")
    runtime.recipes.profiles[app] = record["profile"]
    runtime.recipes.packages[app] = record["package"]
    runtime.recipes.inputs[app] = record["inputs"]
    runtime.sources[app] = expected
