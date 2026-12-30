"""Bind source subscriptions to signed-off site build recipes, never to commands."""
from pathlib import Path

from providers.github import canonical
from sdk.contract import digest, fields, label, loads, require

BUNDLED = Path(__file__).resolve().parents[1] / "catalog/registry.json"


def read(path):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 1024 ** 2,
            "invalid_registry_recipes")
    try:
        data = loads(path.read_bytes())
    except (ValueError, OSError, RecursionError):
        require(False, "invalid_registry_recipes")
    fields(data, "version repositories")
    rows = data["repositories"]
    require(type(data["version"]) is int and data["version"] == 1
            and isinstance(rows, list) and 0 < len(rows) <= 128, "invalid_registry_recipes")
    result = {}
    for row in rows:
        fields(row, "repository packages")
        repo = canonical(row["repository"])
        names = row["packages"]
        require(repo not in result and isinstance(names, list) and 0 < len(names) <= 128,
                "invalid_registry_recipes")
        for package in names:
            require(isinstance(package, str), "invalid_registry_recipes")
            kind, _, name = package.partition("/")
            require(kind in ("app", "bundle") and label(name), "invalid_registry_recipes")
        require(len(names) == len(set(names)), "invalid_registry_recipes")
        result[repo] = sorted(names)
    return result


def subscribe(source, root):
    path = root / "registry.json"
    if path.exists() or path.is_symlink():
        data = read(path)
        source.update(_registry=data, registry_recipes=sum(map(len, data.values())),
                      fingerprint=digest([source["fingerprint"], data]))


def materialize(site, sources):
    # Operator config pins each catalog URL. A subscription cannot introduce a
    # different publisher, an executable or a grant. Private source visibility
    # remains bounded by the site's explicit package scopes.
    for cfg in site.get("distributions", {}).values():
        if "recipe_sources" not in cfg:
            continue
        mapping = {}
        for sid, url in cfg["recipe_sources"].items():
            source = sources.get(sid)
            if not source or source.get("removed") or not source["enabled"] or source["url"] != url:
                continue
            rows = source.get("_registry")
            if rows is None and source.get("official"):
                rows = read(BUNDLED)
            for repo, packages in (rows or {}).items():
                for name in packages:
                    if name in cfg["packages"]:
                        mapping.setdefault(name, set()).add(repo)
        cfg["build_sources"] = {key: sorted(values) for key, values in mapping.items()}
