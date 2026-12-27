"""Read deployment evidence without invoking Compose, Docker or repository code."""
import os
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import ClassVar

from sdk.contract import Refusal, label, require
from sdk.manifest import inside


def entry(root, name, *, directory=False):
    """Accept only paths inside this snapshot, also when reading on another OS."""
    require(isinstance(name, str) and not any(c in name for c in "\\:\0")
            and ".git" not in Path(name).parts, "invalid_path")
    target = inside(root, name)
    require(target.is_dir() if directory else target.is_file() and target.stat().st_nlink == 1,
            "invalid_path")
    return target


def read(path):
    require(path.stat().st_size <= 1 << 20, "file_too_large")
    return path.read_text(encoding="utf-8-sig")


def compose(path):
    """Support Compose's common anchor/merge pattern, but bound expanded data.

    Treat plain scalar values as strings (YAML 1.1 otherwise turns '80:20'
    into a sexagesimal number). No .env or ambient process interpolation.
    """
    try:
        import yaml
    except ImportError:
        raise Refusal("yaml_parser_unavailable") from None

    class Loader(yaml.SafeLoader):
        yaml_implicit_resolvers: ClassVar = {"<": yaml.SafeLoader.yaml_implicit_resolvers["<"]}

        def get_single_data(self):
            node = self.get_single_node()
            require(isinstance(node, yaml.MappingNode), "invalid_compose")
            pending, budget, size = [(node, 0)], 65536, 4 << 20
            while pending:
                item, depth = pending.pop()
                budget -= 1
                if isinstance(item, yaml.ScalarNode):
                    size -= len(item.value)
                require(budget >= 0 and size >= 0 and depth < 64, "compose_too_complex")
                if isinstance(item, yaml.MappingNode):
                    seen = set()
                    for key, value in item.value:
                        require(isinstance(key, yaml.ScalarNode) and key.value not in seen,
                                "invalid_or_duplicate_key")
                        seen.add(key.value)
                        size -= len(key.value)
                        pending.append((value, depth + 1))
                elif isinstance(item, yaml.SequenceNode):
                    pending.extend((v, depth + 1) for v in item.value)
            return self.construct_document(node)

    try:
        doc = yaml.load(read(path), Loader)
    except yaml.YAMLError:
        raise Refusal("invalid_compose") from None
    require("include" not in doc, "compose_include_requires_resolution")
    services = doc.get("services")
    require(type(services) is dict and 0 < len(services) <= 512, "invalid_compose_services")
    graph = TopologicalSorter()
    for name, service in services.items():
        label(name)
        require(type(service) is dict and ("build" in service or "image" in service),
                "invalid_compose_service")
        for dep in depends(service):
            require(label(dep) in services and dep != name, "unknown_compose_dependency")
        graph.add(name, *depends(service))
    try:
        graph.prepare()
    except CycleError:
        raise Refusal("compose_dependency_cycle") from None
    return doc


def depends(service):
    deps = service.get("depends_on", {})
    if isinstance(deps, list):
        return {label(name): {} for name in deps}
    require(type(deps) is dict and all(type(v) is dict for v in deps.values()),
            "invalid_depends_on")
    return deps


def init_services(doc):
    return {name for service in doc["services"].values()
            for name, dep in depends(service).items()
            if dep.get("condition") == "service_completed_successfully"}


def _port(target, protocol="tcp"):
    if (isinstance(target, (str, int)) and re.fullmatch(r"[0-9]{1,5}", str(target))
            and 1 <= int(target) <= 65535 and protocol in ("tcp", "udp")):
        return int(target), protocol


def _probe(test):
    """Only a literal local HTTP health check is evidence for an HTTP endpoint."""
    if isinstance(test, list):
        test = " ".join(str(s) for s in test)
    match = re.search(
        r"\b(https?)://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])"
        r"(?::(\d{1,5}))?(/[A-Za-z0-9._~/-]*)?(?=[\s'\"),]|$)", str(test))
    if match:
        scheme, port, url = match.groups()
        if not url or not {"..", "."}.intersection(url.split("/")):
            return int(port or (443 if scheme == "https" else 80)), scheme, url or "/"


def _dockerfile(path):
    # Only the last stage describes the image being started.
    ports, test = set(), None
    for line in re.sub(r"\\\r?\n", " ", read(path)).splitlines():
        op, _, arg = line.strip().expandtabs().partition(" ")
        if op.upper() == "FROM":
            ports, test = set(), None
        elif op.upper() == "EXPOSE":
            for target in arg.split():
                number, _, protocol = target.partition("/")
                port = _port(number, protocol.lower() or "tcp")
                if port:
                    ports.add(port)
        elif op.upper() == "HEALTHCHECK":
            test = arg
    return ports, test


def _ports(values, missing):
    result = set()
    for value in values:
        if isinstance(value, dict):
            port = _port(value.get("target"), value.get("protocol", "tcp"))
        else:
            value = _defaults(str(value))
            target, _, proto = value.rpartition(":")[2].partition("/")
            port = _port(target, proto or "tcp")
        if port:
            result.add(port)
        else:
            missing.add("container_port")
    return result


def _defaults(text):
    return re.sub(r"\$\{[A-Za-z_]\w*:?-([^{}]*)\}", r"\1", text)


def _compose_build(root, file, build, missing):
    """Compose resolves context from its directory and Dockerfile from context."""
    if isinstance(build, str):
        build = {"context": build}
    require(type(build) is dict, "invalid_build")
    if set(build) - {"context", "dockerfile"}:
        missing.add("build_options")
    context, file_name = build.get("context", "."), build.get("dockerfile", "Dockerfile")
    require(type(context) is str and type(file_name) is str, "invalid_build")
    if "$" in context or "$" in file_name or "://" in context:
        missing.add("build_context")
        return
    directory = Path(file).parent / context
    # A nested Compose can refer to its own repository root via ../.
    directory = Path(os.path.normpath(directory))
    path = Path(os.path.normpath(directory / file_name))
    if any(p.is_absolute() or ".." in p.parts or ":" in str(p)
           for p in (directory, path)):
        missing.add("external_build_context")
        return
    directory, path = directory.as_posix(), path.as_posix()
    try:
        entry(root, directory, directory=True)
        entry(root, path)
    except Refusal:
        missing.add("build_context")
        return
    return {"file": path, "context": directory}


def _runtime_needs(doc, service, missing):
    # Return field names only. Never return values, hosts, credentials or commands.
    for field in ("env_file", "secrets", "configs", "extends", "profiles"):
        if service.get(field):
            missing.add(field)
    env = service.get("environment") or {}
    require(type(env) in (dict, list), "invalid_environment")
    if ((isinstance(env, list) and any("=" not in str(v) for v in env))
            or (isinstance(env, dict) and any(v is None or v == "" for v in env.values()))):
        missing.add("environment")
    require(type(service.get("volumes", [])) is list, "invalid_volumes")
    for v in service.get("volumes", []):
        if isinstance(v, dict):
            if v.get("type") == "bind":
                missing.add("host_mount")
            volume = v.get("source")
        else:
            volume, sep, _ = str(v).partition(":")
            if not sep:
                continue
            if volume.startswith(("/", ".", "~", "$")) or "\\" in v or re.match(r"^\w:", v):
                missing.add("host_mount")
        if ((doc.get("volumes") or {}).get(volume) or {}).get("external") == "true":
            missing.add("external_volume")
    for name in service.get("networks", []):
        if ((doc.get("networks") or {}).get(name) or {}).get("external") == "true":
            missing.add("external_network")
    for name in re.findall(r"\$\{([A-Za-z_]\w*):?\?", str(service)):
        missing.add("variable:" + name)


def evidence(root, unit, doc=None):
    """Derive target ports and build inputs, never publish raw source fields."""
    result, missing = {}, set()
    ports, test = set(), None
    build = unit.get("dockerfile")
    if doc:
        source = unit["compose"]
        service = doc["services"][source["service"]]
        _runtime_needs(doc, service, missing)
        ignored = {"image", "build", "ports", "expose", "healthcheck", "depends_on"}
        result["runtime_fields"] = sorted(k for k in service
                                          if k not in ignored and not k.startswith("x-"))
        if "build" in service:
            build = _compose_build(root, source["file"], service["build"], missing)
        elif isinstance(service.get("image"), str):
            image = _defaults(service["image"])
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]*(?:@sha256:[a-f0-9]{64})?", image):
                result["image"] = image
                producers = [key for key, other in doc["services"].items()
                             if "build" in other and other.get("image") == service["image"]]
                if producers:
                    result["build_services"] = producers
                    if len(producers) == 1:
                        recipe = doc["services"][producers[0]]["build"]
                        build = _compose_build(root, source["file"], recipe, missing)
                    else:
                        missing.add("ambiguous_build")
            else:
                missing.add("image")
        else:
            raise Refusal("invalid_image")
    if build:
        result["dockerfile"] = build
        ports, test = _dockerfile(entry(root, build["file"]))
    if doc:
        if "healthcheck" in service:
            check = service["healthcheck"]
            require(type(check) is dict, "invalid_healthcheck")
            test = None if check.get("disable") == "true" else check.get("test")
        explicit = set()
        for field in ("ports", "expose"):
            require(type(service.get(field, [])) is list, "invalid_ports")
            explicit.update(_ports(service.get(field, []), missing))
        ports = explicit or ports
    probe = _probe(test)
    if probe and not ports:
        ports.add((probe[0], "tcp"))
    result["ports"] = []
    for port, protocol in sorted(ports):
        item = dict(port=port, protocol=protocol)
        if probe and port == probe[0] and protocol == "tcp":
            item.update(protocol=probe[1], health=probe[2])
        result["ports"].append(item)
    return result, missing
