"""Discover application boundaries in a read-only repository snapshot.

Returned manifests describe candidates. They never authorize builds, allocate
resources or delegate control over other services in the same Compose file.
"""
import re
from pathlib import Path

from manager.ingress import validate_endpoints
from sdk.contract import Refusal, fields, label, require
from sdk.discovery_compose import compose, depends, entry, evidence, init_services
from sdk.manifest import manifest, names, order, read_document

_COMPOSE = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
_MANIFEST = ("deployment.yaml", "deployment.yml")
_SOURCES = ("compose", "dockerfile", "oiapp", "native")


def _locations(root):
    yield root
    if (root / "deploy").exists():
        deploy = entry(root, "deploy", directory=True)
        yield deploy
        for folder in sorted(deploy.iterdir()):
            if folder.is_dir():
                yield entry(root, folder.relative_to(root).as_posix(), directory=True)


def _files(root, folders, candidates):
    for folder in folders:
        for name in candidates:
            path = folder / name
            if path.exists() or path.is_symlink():
                yield path.relative_to(root).as_posix()


def _project(text):
    project = re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")
    return label(project)


def _build(build):
    fields(build, "targets")
    targets = build["targets"]
    require(type(targets) is dict and 0 < len(targets) <= 32, "invalid_build_targets")
    for name, target in targets.items():
        label(name)
        fields(target, "platform recipe outputs distribution", "requires")
        label(target["recipe"])
        names(target.get("requires", []))
        require(isinstance(target["platform"], str)
                and re.fullmatch("[a-z0-9_-]+/[a-z0-9_-]+", target["platform"])
                and target["distribution"] == "download", "invalid_build_target")
        files = names(target["outputs"])
        require(0 < len(files) <= 32 and len({n.casefold() for n in files}) == len(files),
                "invalid_build_outputs")


def _validate(root, doc):
    fields(doc, "version project units", "inputs dependencies provides endpoints maintenance build")
    require(type(doc["version"]) is int and doc["version"] == 2, "wrong_manifest")
    label(doc["project"])
    units, deps = doc["units"], doc.get("dependencies", {})
    if "build" in doc:
        _build(doc["build"])
    require(type(units) is dict and type(deps) is dict and
            (units or ("build" in doc and not (deps or doc.get("provides") or doc.get("endpoints")))),
            "invalid_units")
    names(doc.get("inputs", []))
    for key, value in deps.items():
        label(key)
        fields(value, "kind capabilities", "ready allocate share project version")
        require(value["kind"] in ("resource", "deployment"), "invalid_dependency")
        names(value["capabilities"])
        names(value.get("ready", []))
        require(type(value.get("allocate", False)) is bool, "invalid_allocation")
        if value["kind"] == "deployment":
            require("allocate" not in value, "invalid_allocation")
            if "project" in value:
                label(value["project"])
            if "version" in value:
                label(value["version"])
        else:
            require("project" not in value and "version" not in value, "invalid_resource")
        if "share" in value:
            parts = value["share"].split("/")
            require(len(parts) == 2 and all(label(x) for x in parts), "invalid_share")
        require(value["capabilities"] or "project" in value, "missing_capability")
    for key, unit in units.items():
        label(key)
        fields(unit, "", "bindings ready requires " + " ".join(_SOURCES))
        sources = unit.keys() & set(_SOURCES)
        require(len(sources) == 1, "ambiguous_unit_source")
        kind = sources.pop()
        source = unit[kind]
        if kind == "compose":
            fields(source, "file service")
            label(source["service"])
        elif kind == "dockerfile":
            fields(source, "file context")
            entry(root, source["context"], directory=True)
        else:
            fields(source, "file")
        entry(root, source["file"])
        for slot, dep in unit.get("bindings", {}).items():
            require(label(slot) and label(dep) in deps, "unknown_dependency")
        names(unit.get("ready", []))
        names(unit.get("requires", []))
    order(units)
    for key, value in doc.get("provides", {}).items():
        label(key)
        fields(value, "unit capabilities")
        require(label(value["unit"]) in units and names(value["capabilities"]),
                "invalid_provision")
    maintenance = doc.get("maintenance", {})
    fields(maintenance, "", "before_update verify on_failure")
    require(maintenance.get("on_failure", "pause") in ("pause", "rollback"))
    for action in ("before_update", "verify"):
        names(maintenance.get(action, []))
    for key, endpoint in doc.get("endpoints", {}).items():
        label(key)
        require(isinstance(endpoint, dict) and label(endpoint["unit"]) in units,
                "unknown_endpoint_unit")


def _candidate(doc, path=None):
    name = doc["project"]
    return dict(project=name, manifest=doc, inferred=not path,
                path=path or f"deploy/{name}/deployment.yaml",
                missing=list(doc.get("inputs", [])), evidence={})


def _endpoints(row, key, observed):
    """Resolve unambiguous facts, retaining any explicit configuration."""
    doc = row["manifest"]
    endpoints = doc.get("endpoints", {})
    configured = [x for x in endpoints.values() if x["unit"] == key]
    for endpoint in configured:
        same = [x for x in observed if x["port"] == endpoint.get("port", x["port"])
                and (x["protocol"] == "udp") == (endpoint.get("protocol", x["protocol"]) == "udp")]
        if len(same) == 1:
            for field, value in same[0].items():
                endpoint.setdefault(field, value)
        if observed and not same:
            row["missing"].append(key + ":port_conflict")
        if same and same[0].get("health") and (
                same[0]["health"] != endpoint.get("health")
                or same[0]["protocol"] != endpoint["protocol"]):
            row["missing"].append(key + ":health_conflict")
    if not configured and observed:
        for item in observed:
            name = key if len(observed) == 1 else f"{key}-{item['port']}-{item['protocol']}"
            require(name not in endpoints, "ambiguous_endpoint")
            endpoints[name] = dict(item, unit=key)
        doc["endpoints"] = endpoints


def _connect(row, key, service, provider, peer):
    """Translate depends_on to an intra-application order or a peer requirement."""
    doc = row["manifest"]
    unit = doc["units"][key]
    if provider is row:
        if peer not in unit.setdefault("requires", []):
            unit["requires"].append(peer)
        return
    deps = doc.setdefault("dependencies", {})
    name = provider["project"]
    caps = {c for output in provider["manifest"].get("provides", {}).values()
            if output["unit"] == peer for c in output["capabilities"]}
    declared = [alias for alias, dep in deps.items() if dep.get("project") == name
                or ("project" not in dep and set(dep["capabilities"]) <= caps)]
    if len(declared) == 1:
        return
    if declared or service in deps:
        row["missing"].append(key + ":dependency:" + service)
        return
    # A Compose edge alone is never evidence of shared identity or credentials.
    deps[service] = dict(kind="deployment", project=name, capabilities=[])


def _resolve(root, row, docs, owners):
    doc = row["manifest"]
    if doc["version"] == 1:
        return
    for key, unit in doc["units"].items():
        source = unit.get("compose")
        definition = docs[source["file"]] if source else None
        details, missing = evidence(root, unit, definition)
        row["evidence"][key] = details
        row["missing"].extend(f"{key}:{item}" for item in sorted(missing))
        _endpoints(row, key, details["ports"])
        if source:
            for name in depends(definition["services"][source["service"]]):
                owner = owners.get((source["file"], name))
                if owner:
                    _connect(row, key, name, *owner)
                else:
                    details.setdefault("init", []).append(name)
                    row["missing"].append(f"{key}:init:{name}")
    endpoints = doc.get("endpoints", {})
    if len(endpoints) == 1:
        next(iter(endpoints.values())).setdefault("default", True)
    if endpoints and not any(v.get("default") for v in endpoints.values()):
        row["missing"].append("default_endpoint")
    validate_endpoints(endpoints, doc["units"])
    _validate(root, doc)


def discover(root, *, project=None):
    """Return application records from a snapshot, never mutating the input.

    project is the repository slug fallback for a single inferred Dockerfile.
    For inferred applications path is a suggested export path, not a file to read.
    Invalid declarations raise ValueError with a relative path and a stable code.
    """
    root = Path(root)
    rows, docs, owners = {}, {}, {}
    current = "."

    def add(row):
        key = row["project"]
        if key in rows:
            raise ValueError(f"{current}: duplicate_project {key} ({rows[key]['path']})")
        rows[key] = row

    try:
        require(root.is_dir() and not root.is_symlink(), "invalid_root")
        locations = list(_locations(root))
        for current in _files(root, locations, _MANIFEST):
            path = entry(root, current)
            require(path.stat().st_size <= 1 << 20, "manifest_too_large")
            doc = read_document(path)
            require(isinstance(doc, dict), "invalid_manifest")
            if doc.get("version") == 1:
                manifest(root, current, label(doc["project"]))
            else:
                _validate(root, doc)
            row = _candidate(doc, current)
            add(row)
            for key, unit in doc["units"].items():
                source = unit.get("compose")
                if not source:
                    continue
                filename, service = source["file"], source["service"]
                canonical = entry(root, filename).relative_to(root).as_posix()
                source["file"] = canonical
                if canonical not in docs:
                    docs[canonical] = compose(entry(root, canonical))
                require(service in docs[canonical]["services"], "unknown_compose_service")
                if (canonical, service) in owners:
                    owner = owners[canonical, service][0]
                    raise ValueError(f"{current}: duplicate_service {canonical}#{service} ({owner['path']})")
                owners[canonical, service] = row, key

        # A nested example or alternative stack never joins an explicit application
        # unless referenced. Root Compose services still need unambiguous ownership.
        folders = [root] if rows else locations
        for current in _files(root, folders, _COMPOSE):
            if current not in docs:
                docs[current] = compose(entry(root, current))
        for current, doc in docs.items():
            # A repository may ship a complete bootstrap stack alongside its
            # deployable units. Explicit owners are still validated and resolved.
            if "x-loom-discovery" in doc:
                config = doc["x-loom-discovery"]
                fields(config, "infer")
                require(config["infer"] in ("true", "false"), "invalid_discovery_mode")
                if config["infer"] == "false":
                    require(any(not r["inferred"] for r in rows.values()), "explicit_manifest_required")
                    continue
            init = init_services(doc)
            for service in doc["services"]:
                if (current, service) in owners or service in init:
                    continue
                unit = dict(compose=dict(file=current, service=service))
                row = _candidate(dict(version=2, project=_project(service), units={service: unit}))
                add(row)
                owners[current, service] = row, service

        if not rows and not docs:
            for current in _files(root, locations, ("Dockerfile",)):
                parent = Path(current).parent
                name = (project or root.name) if parent in (Path("."), Path("deploy")) else parent.name
                unit = dict(dockerfile=dict(file=current, context=parent.as_posix()))
                add(_candidate(dict(version=2, project=_project(name), units={"web": unit})))
        for row in rows.values():
            current = row["path"]
            _resolve(root, row, docs, owners)
    except Refusal as exc:
        raise ValueError(f"{current}: {exc.code}") from None
    except (AttributeError, KeyError, TypeError, RecursionError, UnicodeError, OSError):
        raise ValueError(f"{current}: invalid_source") from None
    return [rows[name] for name in sorted(rows)]
